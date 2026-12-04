"""``doberman patrol`` の 1 件ずつの呼び出しの時間切れ（#3260）。

実 LLM は呼ばない。対象ごとのモジュールの ``resolve`` を、prompt に ``HANG`` を含む 1 件だけ応答を返さない偽の
backend に差し替え、時間切れを短くして confined の子の中（``IN_CONTAINER_ENV``）として走らせる。
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import data_tags, digest, minutes_tags, tagging, work_tags
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement

_LIMIT = 0.5
_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")
_DATA = Path("2_Data")
# 対象ごとの (モジュール, 失敗のイベント, 置く 3 件, 応答しない 1 件)。
_TARGETS = {
    "minutes": (minutes_tags, "minutes_tag_failed", ["20251201_0900_a.md", "20251202_0900_b.md", "20251203_0900_c.md"]),
    "work": (work_tags, "work_tag_failed", ["20261101_0900_a", "20261102_0900_b", "20261103_0900_c"]),
    "data": (data_tags, "data_tag_failed", ["資料/a.md", "資料/b.md", "資料/c.md"]),
}
_HANGS = {"minutes": "20251202_0900_b.md", "work": "20261102_0900_b", "data": "資料/b.md"}


def _reply(prompt: str) -> dict:
    if "作業フォルダ名" not in prompt and "データ: " not in prompt and "フォルダ: " not in prompt:  # 議事録
        return {"participants": ["山田"], "agenda": ["予算"]}
    keys = re.search(r"返す項目: (.+)\n", prompt)[1].split(", ")  # type: ignore[index]
    values = {"status": "進行中", "summary": "概要", "continues": "", "kind": "その他", "topic": "話題"}
    return {key: values[key] for key in keys}


class _Fake:
    """``HANG`` を含む prompt には応答しない。``delay`` 秒待ってから答える。開いた・閉じた回数を数える。"""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.opened = 0
        self.closed: list[type[BaseException] | None] = []
        self.prompts: list[str] = []

    def resolve(self, spec, *, ctx, backend_name):
        return self

    async def __aenter__(self):
        self.opened += 1
        return self

    async def __aexit__(self, exc_type, *args: object) -> bool:
        self.closed.append(exc_type)
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        if "HANG" in prompt:
            await asyncio.Event().wait()
        await asyncio.sleep(self.delay)
        return TurnResult(text="", session_id="sess", structured_output=_reply(prompt))


@pytest.fixture(autouse=True)
def _short_limit(monkeypatch):
    monkeypatch.setattr(tagging, "CALL_TIMEOUT_SECONDS", _LIMIT)
    from datetime import date

    from doggies.commands.doberman import minutes_bury

    # 2025-12 の議事録を当月にして、移動の段（#3205）で動かさない。
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2025, 12, 15))


def _place(project: Path, target: str, *, hang: bool = True) -> None:
    """3 件を置く（1 件は応答しない中身）。``hang=False`` なら、応答しない 1 件だけを応答する中身に置き直す。"""
    for name in _TARGETS[target][2] if hang else [_HANGS[target]]:
        body = "HANG\n" if hang and name == _HANGS[target] else f"本文 {name}\n"
        if target == "minutes":
            (project / _MINUTES).mkdir(parents=True, exist_ok=True)
            (project / _MINUTES / name).write_text(f"# 会議 {name}\n{body}", encoding="utf-8")
        elif target == "work":
            (project / _WORK / name / "v1/outputs").mkdir(parents=True, exist_ok=True)
            (project / _WORK / name / "v1/outputs/findings.md").write_text(body, encoding="utf-8")
        else:
            (project / _DATA / name).parent.mkdir(parents=True, exist_ok=True)
            (project / _DATA / name).write_text(body, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    return tmp_path


def _patrol(project: Path, target: str, fake: _Fake, monkeypatch, *args: str) -> tuple[int, dict]:
    monkeypatch.setattr(_TARGETS[target][0], "resolve", fake.resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", target, "--json", *args])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("target", ["minutes", "work"])
def test_ac1_ac2_ac3_ac4_one_call_without_response_times_out_and_the_rest_are_written(project, monkeypatch, target):
    _place(project, target)
    hang = _HANGS[target]
    code, payload = _patrol(project, target, fake := _Fake(), monkeypatch)
    # AC-1/AC-2: 応答しない 1 件だけが時間切れで失敗し、ほかの 2 件は書かれ、実行は終わる（失敗があれば 1）
    assert code == 1
    outcomes = {item["path"]: (item["outcome"], item["reason"]) for item in payload["tag"]["results"]}
    assert outcomes[hang] == ("failed", "timeout")
    assert [o for path, o in outcomes.items() if path != hang] == [("written", None)] * 2
    assert payload["tag"] | {"written": 2, "failed": 1} == payload["tag"]
    failed = [e["payload"] for e in _events(project) if e["event"] == _TARGETS[target][1]]
    assert len(failed) == 1 and failed[0] | {"file": hang, "reason": "timeout", "limit_seconds": _LIMIT} == failed[0]
    assert _LIMIT <= failed[0]["waited_seconds"] < 10
    # AC-3: 時間切れの 1 件も含め、開いた backend はすべて閉じた（時間切れは取り消しとして閉じる）
    assert fake.opened == 3 and len(fake.closed) == 3
    assert fake.closed.count(asyncio.CancelledError) == 1
    # AC-4: もう一度実行すると、時間切れの 1 件が対象に戻り、今度は書かれる
    _place(project, target, hang=False)
    code, payload = _patrol(project, target, again := _Fake(), monkeypatch)
    assert code == 0
    assert [(item["path"], item["outcome"]) for item in payload["tag"]["results"]] == [(hang, "written")]
    assert len(again.prompts) == 1


def test_data_file_without_response_times_out_and_the_other_lines_are_kept(project, monkeypatch):
    """データ（#3501）: 応答しないファイルだけが失敗し、ほかの行は書かれ、フォルダには聞かない。次の実行で続く。"""
    _place(project, "data")
    code, payload = _patrol(project, "data", fake := _Fake(), monkeypatch)
    assert code == 1
    outcomes = {item["path"]: (item["outcome"], item["reason"]) for item in payload["tag"]["results"]}
    assert outcomes == {"資料/b.md": ("failed", "timeout"), "資料/": ("written", None)}
    failed = [e["payload"] for e in _events(project) if e["event"] == "data_tag_failed"]
    expected = {"file": "資料/b.md", "reason": "timeout", "limit_seconds": _LIMIT}
    assert len(failed) == 1 and failed[0] | expected == failed[0]
    assert fake.opened == 3 and len(fake.closed) == 3 and fake.closed.count(asyncio.CancelledError) == 1
    tag = (project / _DATA / "資料/TAG.md").read_text(encoding="utf-8")
    assert "\ncontents: ''\n" in tag and "- a.md | " in tag and "- c.md | " in tag and "- b.md | " not in tag
    _place(project, "data", hang=False)
    code, payload = _patrol(project, "data", again := _Fake(), monkeypatch)
    assert code == 0 and len(again.prompts) == 2  # b.md と、行の揃ったフォルダ
    assert "- b.md | " in (project / _DATA / "資料/TAG.md").read_text(encoding="utf-8")


def test_ac3_child_process_is_gone_after_timeout(project, monkeypatch):
    """backend が子プロセスを持つとき、時間切れの取り消しで ``__aexit__`` が子を止め終えてから次へ進む。"""
    children: list[asyncio.subprocess.Process] = []

    class _WithChild(_Fake):
        async def __aenter__(self):
            child = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)")
            children.append(child)
            self.child = child
            return await super().__aenter__()

        async def __aexit__(self, exc_type, *args: object) -> bool:
            self.child.kill()
            await self.child.wait()
            return await super().__aexit__(exc_type, *args)

    monkeypatch.setattr(minutes_tags, "CONCURRENCY", 1)
    _place(project, "minutes")
    fakes: list[_WithChild] = []

    def resolve(spec, *, ctx, backend_name):
        fakes.append(be := _WithChild())
        return be

    monkeypatch.setattr(minutes_tags, "resolve", resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "minutes", "--json"])
    assert result.exit_code == 1
    assert len(children) == 3 and all(child.returncode is not None for child in children)


def test_ac5_doctor_shows_the_timed_out_target_and_seconds_waited(project, monkeypatch):
    _place(project, "work")
    _patrol(project, "work", _Fake(), monkeypatch)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    report = json.loads(result.output)["runs"][0]
    failed = next(e for e in report["events"] if e["event"] == "work_tag_failed")
    # 作業の file は 3_Work/ からの場所（#3308）
    assert failed | {"reason": "timeout", "file": f"3_Work/{_HANGS['work']}", "limit_seconds": _LIMIT} == failed
    assert failed["waited_seconds"] >= _LIMIT
    assert "work_tag_failed" in report["failures"]
    human = CliRunner().invoke(cli, ["doctor", "doberman", str(project)])
    assert "waited_seconds" in human.output and _HANGS["work"] in human.output


@pytest.mark.parametrize("target", ["work", "data"])
def test_human_output_explains_timeout(project, monkeypatch, target):
    _place(project, target)
    monkeypatch.setattr(_TARGETS[target][0], "resolve", _Fake().resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", target])
    assert "LLM の応答が決まった時間内に無かったので打ち切りました。次の実行でやり直します" in result.output


def test_human_output_explains_timeout_for_minutes(project, monkeypatch):
    _place(project, "minutes")
    monkeypatch.setattr(minutes_tags, "resolve", _Fake().resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "minutes"])
    assert f"{_HANGS['minutes']}（LLM の応答が決まった時間内に無かったので打ち切りました" in result.output


def test_ac7_slow_call_within_the_limit_still_succeeds(project, monkeypatch):
    monkeypatch.setattr(tagging, "CALL_TIMEOUT_SECONDS", 2.0)
    _place(project, "minutes")
    _place(project, "minutes", hang=False)
    code, payload = _patrol(project, "minutes", _Fake(delay=0.5), monkeypatch)
    assert code == 0
    assert payload["tag"] | {"written": 3, "failed": 0} == payload["tag"]


def test_semaphore_is_released_by_a_timed_out_call(project, monkeypatch):
    """同時に 1 件しか呼ばないときも、時間切れの 1 件が枠を返し、後ろの件が処理される。"""
    monkeypatch.setattr(work_tags, "CONCURRENCY", 1)
    _place(project, "work")
    code, payload = _patrol(project, "work", _Fake(), monkeypatch)
    assert code == 1 and payload["tag"] | {"written": 2, "failed": 1} == payload["tag"]


def test_outer_cancel_is_not_turned_into_timeout():
    """利用者の停止・Ctrl+C（外からの取り消し）は時間切れにせず、そのまま伝える。"""

    async def scenario() -> None:
        task = asyncio.create_task(tagging.call(asyncio.Event().wait()))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_timeout_error_from_the_backend_is_a_call_failure():
    """backend の中で起きた ``TimeoutError`` は、この時間切れではないので ``call_failed`` にする。"""

    async def raises() -> TurnResult:
        raise TimeoutError

    with pytest.raises(tagging.Failed) as caught:
        asyncio.run(tagging.call(raises()))
    assert caught.value.reason == "call_failed" and caught.value.fields == {"detail": "TimeoutError"}


def test_limits_are_five_minutes_per_item_and_fifteen_per_digest_bundle(monkeypatch):
    """整備の 1 件は 300 秒、要点の書き出しの 1 束（入力が大きい）は 900 秒。"""
    monkeypatch.undo()  # 短くした上限（``_short_limit``）を戻す
    assert tagging.CALL_TIMEOUT_SECONDS == 300
    assert digest.DIGEST_TIMEOUT_SECONDS == 900
