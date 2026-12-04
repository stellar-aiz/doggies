"""1 回の整備で 50 件まで補い、しまう先の判断は 20 件までにする（#3433）。

実 LLM は呼ばない。対象ごとの補完の stage（``minutes_tags``・``work_tags``・``data_tags`` の ``resolve``）と
bury の判断の stage（``bury.resolve``）を、決まった値を返す偽の backend に差し替え、confined の子の中
（``IN_CONTAINER_ENV``）として走らせる。前提データは Issue の検証方針のとおり、対象ごとに補完の要る項目を
55 件置く。provider の利用上限は、決まった件数を答えた後の呼び出しを ``BackendFailure`` で落として模擬する。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import bury, data_tags, minutes_bury, minutes_tags, patrol, stages, work_tags
from doggies.domain.common.ports import TurnMetrics, TurnResult
from doggies.domain.doberman.maintenance import UNDECIDED
from doggies.services import confinement
from doggies.services.llm.backend import REASON_PROVIDER_ERROR, BackendFailure

_COUNT = 55
_INPUT_TOKENS, _OUTPUT_TOKENS = 25_000, 150  # 1 件あたり（Issue の実測の平均に近い値）
_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")
_DATA = Path("2_Data")
_LAYOUT = """---
folders:
  - name: WS1_営業
    description: 営業改革の会議・資料
---

営業の話は WS1_営業 へ。
"""


def _keys(prompt: str) -> list[str]:
    return re.search(r"返す項目: (.+)\n", prompt)[1].split(", ")  # type: ignore[index]


def _minutes_item(prompt: str) -> str:
    return re.search(r"# 会議 (\d+)\r?\n", prompt)[1]  # type: ignore[index]


def _work_item(prompt: str) -> str:
    return re.search(r"作業フォルダ名: (.+)\n", prompt)[1]  # type: ignore[index]


def _data_item(prompt: str) -> str:
    return re.search(r"(?:データ|フォルダ): (.+)\n", prompt)[1]  # type: ignore[index]


def _reply(spec, prompt: str) -> dict:
    if spec is stages.DOBERMAN_BURY:
        return {"folder": "WS1_営業" if "営業" in prompt[prompt.index("<<</フォルダ構成") :] else UNDECIDED}
    if spec is stages.DOBERMAN_TAG_MINUTES:
        return {"participants": ["山田"], "agenda": ["営業の定例"]}
    if spec is stages.DOBERMAN_TAG_WORK:
        values = {"status": "進行中", "summary": f"{_work_item(prompt)} の概要", "continues": ""}
        return {key: values[key] for key in _keys(prompt)}
    assert spec in (stages.DOBERMAN_TAG_DATA, stages.DOBERMAN_TAG_DATA_FOLDER)
    item = _data_item(prompt)
    values = {"kind": "文書・報告書", "summary": f"{item} の営業資料", "topic": "営業", "short_name": "資料"}
    return {key: values[key] for key in _keys(prompt)}


_ITEM_OF: dict[object, Callable[[str], str]] = {
    stages.DOBERMAN_TAG_MINUTES: _minutes_item,
    stages.DOBERMAN_TAG_WORK: _work_item,
    stages.DOBERMAN_TAG_DATA: _data_item,
    stages.DOBERMAN_TAG_DATA_FOLDER: _data_item,
}


class _Fake:
    """stage ごとに応答を返す偽の backend。``quota`` 件の補完に答えた後は、利用上限に当たったように落ちる。"""

    def __init__(self, quota: int | None = None) -> None:
        self.quota = quota
        self.tagged: list[str] = []
        self.judged = 0
        self.refused = 0

    def resolve(self, spec, *, ctx, backend_name):
        return _Session(self, spec)


class _Session:
    def __init__(self, fake: _Fake, spec) -> None:
        self.fake, self.spec = fake, spec

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        fake = self.fake
        if self.spec is stages.DOBERMAN_BURY:
            fake.judged += 1
        else:
            if fake.quota is not None and len(fake.tagged) >= fake.quota:
                fake.refused += 1
                raise BackendFailure("usage limit reached", reason=REASON_PROVIDER_ERROR, phase="turn")
            fake.tagged.append(_ITEM_OF[self.spec](prompt))
        metrics = TurnMetrics(input_tokens=_INPUT_TOKENS, output_tokens=_OUTPUT_TOKENS)
        return TurnResult(text="", session_id="sess", structured_output=_reply(self.spec, prompt), metrics=metrics)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    # 議事録と作業は今月の名前にして、日付の移動をさせない（補完の件数だけを見る）。
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 16))
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)


def _stamp(i: int) -> str:
    return f"20261110_{i // 60:02d}{i % 60:02d}"


def _seed(project: Path, target: str) -> None:
    for i in range(_COUNT):
        if target == "minutes":
            path = project / _MINUTES / f"{_stamp(i)}_会議{i:02d}.md"
            text = f"# 会議 {i}\n営業の定例\n"
        elif target == "work":
            path = project / _WORK / f"{_stamp(i)}_作業{i:02d}" / "v1" / "outputs" / "memo.md"
            text = f"# 作業 {i}\n"
        else:
            path = project / _DATA / f"営業_資料{i:02d}.txt"
            text = f"営業の資料 {i}\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def child(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    return tmp_path


def _patrol(project: Path, fake: _Fake, monkeypatch, target: str, *args: str) -> tuple[int, dict]:
    for module in (bury, minutes_tags, work_tags, data_tags):
        monkeypatch.setattr(module, "resolve", fake.resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", target, "--json", *args])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _started(project: Path) -> dict:
    return next(event["payload"] for event in _events(project) if event["event"] == "patrol_started")


#: 1 件ずつの補完を数える対象。データは 1 件ごとではなくフォルダごとにタグを書くので、上限と続きの試験は
#: ``test_doberman_patrol_data.py`` にある（#3501）。
_TARGETS = ("minutes", "work")


# ---------------------------------------------------------------------------
# AC-2: 55 件から 50 件、再実行で残り 5 件
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", _TARGETS)
def test_ac2_fifty_of_fiftyfive_then_the_remaining_five(child, monkeypatch, target):
    _seed(child, target)
    code, payload = _patrol(child, first := _Fake(), monkeypatch, target, "--limit", "50")
    assert code == 0, payload
    tag = payload["tag"]
    assert (tag["outcome"], tag["limit"], tag["processed"], tag["written"], tag["failed"], tag["remaining"]) == (
        "processed",
        50,
        50,
        50,
        0,
        5,
    )
    assert len(first.tagged) == len(set(first.tagged)) == 50
    code, payload = _patrol(child, second := _Fake(), monkeypatch, target, "--limit", "50")
    assert code == 0, payload
    assert (payload["tag"]["processed"], payload["tag"]["remaining"]) == (5, 0)
    assert sorted(second.tagged) == sorted({*map(str, _all_items(target))} - set(first.tagged))


def _all_items(target: str) -> list[str]:
    if target == "minutes":
        return [str(i) for i in range(_COUNT)]
    if target == "work":
        return [f"{_stamp(i)}_作業{i:02d}" for i in range(_COUNT)]
    return [f"営業_資料{i:02d}.txt" for i in range(_COUNT)]


# ---------------------------------------------------------------------------
# AC-4: 途中で利用上限に当たっても、書けた分は残り、次の実行は残りから
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", _TARGETS)
def test_ac4_quota_mid_run_keeps_done_items_and_resumes_from_the_rest(child, monkeypatch, target):
    _seed(child, target)
    code, payload = _patrol(child, capped := _Fake(quota=30), monkeypatch, target, "--limit", "50")
    tag = payload["tag"]
    assert code == 1  # 失敗した項目があれば終了コード 1
    assert (tag["written"], tag["failed"], capped.refused) == (30, 20, 20)
    assert tag["remaining"] == _COUNT - 30
    done = _snapshot(child, target)
    code, payload = _patrol(child, healthy := _Fake(), monkeypatch, target, "--limit", "50")
    assert code == 0, payload
    assert (payload["tag"]["written"], payload["tag"]["remaining"]) == (_COUNT - 30, 0)
    # 完了済みの 30 件は聞き直さず、書いた内容も変えない。
    assert not set(healthy.tagged) & set(capped.tagged)
    after = _snapshot(child, target)
    assert {path: after[path] for path in done} == done


def _snapshot(project: Path, target: str) -> dict[str, bytes]:
    """補完で書いたもの（議事録・TAG.md・データのメタデータ）。"""
    if target == "minutes":
        files = (project / _MINUTES).glob("*_会議*.md")
        return {p.name: p.read_bytes() for p in files if p.read_bytes().startswith(b"---")}
    if target == "work":
        return {p.parent.name: p.read_bytes() for p in (project / _WORK).glob("*/TAG.md")}
    root = project / ".doggies/doberman/data-tags"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------
# AC-3: 補完は 50 件、しまう先の判断は 20 件
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["minutes", "data"])
def test_ac3_judge_limit_caps_judgement_while_tagging_fifty(child, monkeypatch, target):
    _seed(child, target)
    root = child / (_MINUTES if target == "minutes" else _DATA)
    (root / "MAINTENANCE.md").write_text(_LAYOUT, encoding="utf-8")
    code, payload = _patrol(child, fake := _Fake(), monkeypatch, target, "--limit", "50", "--judge-limit", "20")
    assert code == 0, payload
    # データは、この実行で判断できる 20 件だけの値を聞き、移した先のフォルダに 1 回聞く（#3501）
    expected = 50 if target == "minutes" else 21
    assert (payload["tag"]["limit"], payload["tag"]["processed"]) == (50, expected)
    judge = payload["bury"]["judge"]
    assert (judge["limit"], judge["judged"], fake.judged) == (20, 20, 20)
    if target == "minutes":
        assert judge["remaining"] >= 30  # 判断の候補は 50 件以上あった
    else:  # 値を聞かなかった残りのデータは、判断の候補にもならずに次の実行を待つ
        waiting = [item for item in payload["bury"]["kept"] if item["reason"] == "awaiting_metadata"]
        assert len(waiting) == _COUNT - 20
    assert {"limit": 50, "judge_limit": 20}.items() <= _started(child).items()


def test_without_judge_limit_judgement_follows_limit_as_before(child, monkeypatch):
    """``--judge-limit`` を付けなければ、判断の上限は今までどおり ``--limit`` と同じ。"""
    _seed(child, "minutes")
    (child / _MINUTES / "MAINTENANCE.md").write_text(_LAYOUT, encoding="utf-8")
    code, payload = _patrol(child, fake := _Fake(), monkeypatch, "minutes", "--limit", "30")
    assert code == 0, payload
    assert (payload["tag"]["processed"], payload["bury"]["judge"]["limit"], fake.judged) == (30, 30, 30)
    assert _started(child)["judge_limit"] == 30


def test_judge_limit_zero_tags_without_judging(child, monkeypatch):
    _seed(child, "minutes")
    (child / _MINUTES / "MAINTENANCE.md").write_text(_LAYOUT, encoding="utf-8")
    code, payload = _patrol(child, fake := _Fake(), monkeypatch, "minutes", "--limit", "5", "--judge-limit", "0")
    assert code == 0, payload
    assert (payload["tag"]["processed"], payload["bury"]["judge"]["judged"], fake.judged) == (5, 0, 0)


# ---------------------------------------------------------------------------
# host と子: 判断の上限を子へ渡す
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("args", "expected"), [((), []), (("--judge-limit", "20"), ["--judge-limit", "20"])])
def test_host_passes_judge_limit_to_the_child_only_when_given(tmp_path, monkeypatch, args, expected):
    _seed(tmp_path, "data")
    calls: list[list[str]] = []
    monkeypatch.setattr(confinement, "reexec_confined", lambda argv, **_k: calls.append(argv) or 0)
    result = CliRunner().invoke(
        cli, ["doberman", "patrol", str(tmp_path), "--target", "data", "--limit", "50", *args, "--backend", "codex"]
    )
    assert result.exit_code == 0, result.output
    assert calls[0][3:] == ["--target", "data", "--limit", "50", *expected, "--backend", "codex"]


def test_judge_limit_alone_wakes_the_child_for_judgement(tmp_path, monkeypatch):
    """``--limit 0`` でも ``--judge-limit`` があれば、MAINTENANCE.md の判断のために子を起こす。"""
    _seed(tmp_path, "minutes")
    (tmp_path / _MINUTES / "MAINTENANCE.md").write_text(_LAYOUT, encoding="utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr(confinement, "reexec_confined", lambda argv, **_k: calls.append(argv) or 0)
    assert patrol.run_patrol(str(tmp_path), target="minutes", limit=0, judge_limit=3) == 0
    assert len(calls) == 1 and calls[0][3:9] == ["--target", "minutes", "--limit", "0", "--judge-limit", "3"]
    calls.clear()
    assert patrol.run_patrol(str(tmp_path), target="minutes", limit=0) == 0
    assert calls == []  # 今までどおり --limit 0 は子も LLM も起こさない


# ---------------------------------------------------------------------------
# AC-5: 50 件の実行のログだけで、対象別の件数・失敗・トークン・実時間を数えられる
# ---------------------------------------------------------------------------


def _tally(events: list[dict]) -> dict:
    """PR に載せた集計と同じ読み方（既存のイベントだけを使う。実行モデルは provider の backend が残す）。"""
    started = next(event["payload"] for event in events if event["event"] == "patrol_started")
    target = started["target"]
    metrics = [event["payload"] for event in events if event["event"] == "turn_metrics"]
    return {
        "backend": started["backend"],
        "target": target,
        "tagged": sum(event["event"] == f"{target}_tagged" for event in events),
        "failed": sum(event["event"] == f"{target}_tag_failed" for event in events),
        "turns": len(metrics),
        "input_tokens": sum(item.get("input_tokens", 0) for item in metrics),
        "output_tokens": sum(item.get("output_tokens", 0) for item in metrics),
        "has_wall_clock": bool(events[0]["ts"]) and bool(events[-1]["ts"]),
    }


@pytest.mark.parametrize("target", _TARGETS)
def test_ac5_fifty_run_log_tallies_items_failures_tokens_and_time(child, monkeypatch, target):
    _seed(child, target)
    _patrol(child, _Fake(quota=45), monkeypatch, target, "--limit", "50", "--backend", "codex")
    assert _tally(_events(child)) == {
        "backend": "codex",
        "target": target,
        "tagged": 45,
        "failed": 5,
        "turns": 45,  # 利用上限で落ちた呼び出しは応答が無いのでトークンも無い
        "input_tokens": 45 * _INPUT_TOKENS,
        "output_tokens": 45 * _OUTPUT_TOKENS,
        "has_wall_clock": True,
    }
