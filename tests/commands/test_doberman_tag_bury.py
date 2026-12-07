"""``doberman tag``・``bury``: ``patrol`` の段を 1 つだけ行うコマンド（#3399 6/6）。

実 LLM は呼ばない。メタデータの段（``minutes_tags``・``work_tags``・``data_tags``）と、``MAINTENANCE.md`` で
しまう先を選ぶ段（``bury``）の ``resolve`` を、stage ごとに決まった値を返す偽の backend に差し替える（既存の patrol の
テストと同じやり方。応答の作り方も既存のテストのものを使う）。confined の子の中として走らせるときは
``IN_CONTAINER_ENV`` を立て、host の振る舞いを見るときは ``reexec_confined`` を差し替えて子の argv を受け取る。
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import bury, data_tags, minutes_bury, minutes_tags, stages, work_tags
from doggies.domain.common.ports import TurnResult
from doggies.domain.doberman.minutes_tag import frontmatter_end
from doggies.services import confinement
from tests.commands.test_doberman_patrol_data import _legacy
from tests.commands.test_doberman_patrol_maintenance import _LAYOUT, _choose, _tag_data
from tests.commands.test_doberman_patrol_work import _reply as _work_reply

_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")
_DATA = Path("2_Data")
_TAGS = Path(".doggies/doberman/data-tags")
_HANDOFF = Path(".doggies/doberman/patrol")
_MINUTES_REPLY = {"participants": ["山田 太郎"], "agenda": ["予算の見直し"]}
_SALES, _EFFICIENCY, _THIS_MONTH = "20260105_0900_営業会議.md", "20260110_0900_効率化会議.md", "20260201_0900_今月.md"
_LAST_WORK, _THIS_WORK = "20260120_0900_先月の調査", "20260205_1000_提案書"
_STEP_KEYS = {"bury", "tag"}


class _Fake:
    """stage ごとに決まった値を返す偽の backend。呼ばれた stage を ``specs`` に残す。"""

    def __init__(self) -> None:
        self.specs: list[object] = []

    def resolve(self, spec, *, ctx, backend_name):
        self.specs.append(spec)
        return _Turn(spec)


class _Turn:
    def __init__(self, spec) -> None:
        self.spec = spec

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        if self.spec is stages.DOBERMAN_TAG_MINUTES:
            reply = dict(_MINUTES_REPLY)
        elif self.spec is stages.DOBERMAN_TAG_WORK:
            reply = _work_reply(prompt)
        elif self.spec in (stages.DOBERMAN_TAG_DATA, stages.DOBERMAN_TAG_DATA_FOLDER):
            reply = _tag_data(prompt)
        else:
            assert self.spec is stages.DOBERMAN_BURY
            reply = _choose(prompt)
        return TurnResult(text="", session_id="sess", structured_output=reply)


@pytest.fixture(autouse=True)
def _fixed(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 2, 15))
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")


def _build(root: Path, *, layout: bool = False) -> Path:
    """先月の議事録 2 件と今月の 1 件（frontmatter なし）、先月と今月の作業、直下のデータ 2 件。"""
    minutes = {_SALES: "# 営業の定例\n本文\n", _EFFICIENCY: "# 効率化の検討\n本文\n", _THIS_MONTH: "# 今月\n"}
    (root / _MINUTES).mkdir(parents=True)
    for name, text in minutes.items():
        (root / _MINUTES / name).write_text(text, encoding="utf-8")
    for work in (_LAST_WORK, _THIS_WORK):
        (root / _WORK / work / "v1/outputs").mkdir(parents=True)
        (root / _WORK / work / "v1/outputs/findings.md").write_text(f"# {work}\n", encoding="utf-8")
    (root / _DATA).mkdir(parents=True)
    (root / _DATA / "営業_売上.csv").write_text("月,売上\n1,100\n", encoding="utf-8")
    (root / _DATA / "効率化_工数.txt").write_text("工数の記録\n", encoding="utf-8")
    if layout:
        for folder in (_MINUTES, _DATA):
            (root / folder / "MAINTENANCE.md").write_text(_LAYOUT, encoding="utf-8")
    return root


def _run(project: Path, verb: str, target: str, monkeypatch, fake: _Fake, *args: str) -> tuple[int, dict]:
    for module in (minutes_tags, work_tags, data_tags, bury):
        monkeypatch.setattr(module, "resolve", fake.resolve)
    result = CliRunner().invoke(cli, ["doberman", verb, str(project), "--target", target, "--json", *args])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1] if lines else {}


def _runs(project: Path, kind: str) -> list[Path]:
    return sorted((project / ".doggies/logs/doberman").glob(f"*-{kind}*"))


def _events(project: Path, kind: str) -> list[dict]:
    run = _runs(project, kind)[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _names(project: Path, kind: str) -> set[str]:
    return {event["event"] for event in _events(project, kind)}


def _files(root: Path) -> dict[str, bytes]:
    """``.doggies/logs`` を除く全ファイルの中身（何も書かなかったことを確かめる）。"""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.relative_to(root).as_posix().startswith(".doggies/logs")
    }


def _work(root: Path) -> dict[str, bytes]:
    """利用者のファイル（``.doggies`` の外）とデータのメタデータ。``patrol`` との比べ合わせに使う。

    確認台帳・時刻を含む印・判断の記録などの ``.doggies`` の中の記録は、実行ごとの値を含むので比べない。
    メタデータの ``tagged_run_id``（書いた実行の run_id）も実行ごとに違うので外す。
    """
    return {
        path: re.sub(rb"tagged_run_id: [^\n]*\n", b"", data)
        for path, data in _files(root).items()
        if not path.startswith(".doggies/") or path.startswith(_TAGS.as_posix())
    }


def _has_frontmatter(path: Path) -> bool:
    return bool(frontmatter_end(path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# AC-4・AC-5: 日付の整理（議事録・作業）
# ---------------------------------------------------------------------------


def test_ac4_bury_minutes_moves_and_rebuilds_the_index_without_metadata(tmp_path, monkeypatch):
    project = _build(tmp_path)
    code, envelope = _run(project, "bury", "minutes", monkeypatch, fake := _Fake())
    assert code == 0 and fake.specs == []
    assert envelope["event"] == "bury_completed"
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "bury", "index"}
    assert {item["to"] for item in payload["bury"]["moved"]} == {f"202601/{_SALES}", f"202601/{_EFFICIENCY}"}
    for name in (_SALES, _EFFICIENCY):
        assert not _has_frontmatter(project / _MINUTES / "202601" / name)  # メタデータは書かない
    assert (
        payload["index"]["outcome"] == "written" and (project / Path(".doggies/index/minutes/ALL_INDEX.md")).is_file()
    )
    names = _names(project, "bury")
    assert {"bury_started", "minutes_buried", "minutes_index_written"} <= names
    assert not {name for name in names if name.startswith("minutes_tag")}


def test_ac5_tag_minutes_fills_metadata_and_rebuilds_the_index_without_moving(tmp_path, monkeypatch):
    project = _build(tmp_path)
    code, envelope = _run(project, "tag", "minutes", monkeypatch, fake := _Fake())
    assert code == 0 and envelope["event"] == "tag_completed"
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "tag", "index"}
    assert payload["tag"]["written"] == 3 and set(fake.specs) == {stages.DOBERMAN_TAG_MINUTES}
    for name in (_SALES, _EFFICIENCY, _THIS_MONTH):
        assert _has_frontmatter(project / _MINUTES / name)  # 移動しない
    assert not (project / _MINUTES / "202601").exists()
    assert payload["index"]["outcome"] == "written"
    names = _names(project, "tag")
    assert {"tag_started", "minutes_tag_settled", "minutes_index_written"} <= names
    assert not {name for name in names if "bury" in name or name == "minutes_buried"}


def test_ac4_bury_work_moves_and_rebuilds_the_index_without_tag_md(tmp_path, monkeypatch):
    project = _build(tmp_path)
    code, envelope = _run(project, "bury", "work", monkeypatch, fake := _Fake())
    assert code == 0 and fake.specs == []
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "bury", "index"}
    assert (project / _WORK / "202601" / _LAST_WORK).is_dir() and (project / _WORK / _THIS_WORK).is_dir()
    assert not list((project / _WORK).rglob("TAG.md"))
    assert payload["index"]["outcome"] == "written"
    assert not {name for name in _names(project, "bury") if name.startswith("work_tag")}


def test_ac5_tag_work_writes_tag_md_without_moving(tmp_path, monkeypatch):
    project = _build(tmp_path)
    code, envelope = _run(project, "tag", "work", monkeypatch, fake := _Fake())
    assert code == 0 and set(fake.specs) == {stages.DOBERMAN_TAG_WORK}
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "tag", "index"}
    for work in (_LAST_WORK, _THIS_WORK):
        assert (project / _WORK / work / "TAG.md").is_file()
    assert not (project / _WORK / "202601").exists()
    assert not {name for name in _names(project, "tag") if name.startswith("work_bury")}


# ---------------------------------------------------------------------------
# AC-4・AC-5: MAINTENANCE.md の整理（議事録・データ）
# ---------------------------------------------------------------------------


def test_ac4_bury_minutes_by_layout_uses_only_the_bury_stage(tmp_path, monkeypatch):
    project = _build(tmp_path, layout=True)
    code, envelope = _run(project, "bury", "minutes", monkeypatch, fake := _Fake())
    assert code == 0 and set(fake.specs) == {stages.DOBERMAN_BURY}
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "maintenance", "bury", "index"}
    assert payload["bury"]["layout"] == "maintenance" and payload["bury"]["judge"]["judged"] == 3
    assert not _has_frontmatter(project / _MINUTES / "WS1_営業" / _SALES)
    assert not _has_frontmatter(project / _MINUTES / "WS2_効率化" / _EFFICIENCY)
    assert (project / _MINUTES / _THIS_MONTH).is_file()  # どれにも当てはまらない
    assert "bury_started" in _names(project, "bury")


def test_ac5_tag_minutes_with_layout_does_not_judge_or_move(tmp_path, monkeypatch):
    project = _build(tmp_path, layout=True)
    code, envelope = _run(project, "tag", "minutes", monkeypatch, fake := _Fake())
    assert code == 0 and set(fake.specs) == {stages.DOBERMAN_TAG_MINUTES}
    assert set(envelope["payload"]) == {"target", "definition", "maintenance", "tag", "index"}
    for name in (_SALES, _EFFICIENCY, _THIS_MONTH):
        assert _has_frontmatter(project / _MINUTES / name)
    assert not (project / _MINUTES / "WS1_営業").exists()


def test_ac5_tag_data_tags_folders_without_moving_loose_files(tmp_path, monkeypatch):
    """#3501: ``tag`` は直置きのファイルを動かさない（タグはフォルダにしか付けられないので、聞くものも無い）。"""
    project = _build(tmp_path, layout=True)
    code, envelope = _run(project, "tag", "data", monkeypatch, fake := _Fake())
    assert code == 0 and fake.specs == []
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "maintenance", "tag", "index"}
    assert payload["tag"]["outcome"] == "nothing_to_do"
    assert (project / _DATA / "営業_売上.csv").is_file() and (project / _DATA / "効率化_工数.txt").is_file()
    assert payload["index"]["outcome"] == "written"


def test_manual_data_429_preserves_loose_metadata_before_classification(tmp_path, monkeypatch):
    project = _build(tmp_path, layout=True)

    class RateLimited(Exception):
        reason = "provider_rate_limited"

    class Limited(_Fake):
        def __init__(self):
            super().__init__()
            self.ready = asyncio.Event()
            self.saved = ""
            self.calls = 0

        def resolve(self, spec, *, ctx, backend_name):
            owner = self

            class Session(_Turn):
                async def turn(self, prompt):
                    assert self.spec is stages.DOBERMAN_TAG_DATA
                    owner.calls += 1
                    if owner.calls == 1:
                        await owner.ready.wait()
                        raise RateLimited()
                    match = re.search(r"^データ: (.+)$", prompt, re.MULTILINE)
                    assert match is not None
                    owner.saved = match[1]
                    owner.ready.set()
                    return await super().turn(prompt)

            return Session(spec)

    code, interrupted = _run(project, "patrol", "data", monkeypatch, limited := Limited())
    assert code == 1 and limited.calls == 2
    assert interrupted["payload"]["tag"]["halted"] == "provider_rate_limited"
    assert interrupted["payload"]["bury"]["judge"]["failed"] == 0
    assert interrupted["payload"]["bury"]["cached_explanations"] == 1
    assert (project / _DATA / limited.saved).exists()

    code, resumed = _run(project, "patrol", "data", monkeypatch, healthy := _Fake())
    assert code == 0 and healthy.specs.count(stages.DOBERMAN_TAG_DATA) == 1
    assert len(resumed["payload"]["bury"]["moved"]) == 2
    assert not (project / _DATA / limited.saved).exists()


def test_manual_data_429_reports_folder_assignment_and_saved_explanations(tmp_path, monkeypatch):
    project = _build(tmp_path, layout=True)
    monkeypatch.setattr(bury, "CONCURRENCY", 1)

    class RateLimited(Exception):
        reason = "provider_rate_limited"

    class Turn(_Turn):
        async def turn(self, prompt):
            if self.spec is stages.DOBERMAN_BURY:
                raise RateLimited()
            return await super().turn(prompt)

    class Limited(_Fake):
        def resolve(self, spec, *, ctx, backend_name):
            return Turn(spec)

    code, result = _run(project, "patrol", "data", monkeypatch, Limited())
    assert code == 1
    tag = result["payload"]["tag"]
    move = result["payload"]["bury"]
    assert (tag["halted"], tag["failed"], tag["unprocessed"], tag["written"]) == ("provider_rate_limited", 0, 0, 0)
    assert (move["judge"]["failed"], move["judge"]["unprocessed"], move["cached_explanations"]) == (1, 1, 2)
    settled = next(event["payload"] for event in _events(project, "patrol") if event["event"] == "data_bury_completed")
    assert (settled["judge_failed"], settled["judge_unprocessed"], settled["cached_explanations"]) == (1, 1, 2)
    code, _ = _run(project, "patrol", "data", monkeypatch, healthy := _Fake())
    assert code == 0 and stages.DOBERMAN_TAG_DATA not in healthy.specs


def test_ac4_bury_data_moves_by_judgement_on_old_metadata_without_writing_tags(tmp_path, monkeypatch):
    project = _build(tmp_path, layout=True)
    for name in ("営業_売上.csv", "効率化_工数.txt"):
        _legacy(project, name, summary=name)
    code, envelope = _run(project, "bury", "data", monkeypatch, fake := _Fake())
    assert code == 0 and set(fake.specs) == {stages.DOBERMAN_BURY}
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "maintenance", "bury", "index"}
    assert (project / _DATA / "WS1_営業/営業_売上.csv").is_file()
    assert (project / _DATA / "WS2_効率化/効率化_工数.txt").is_file()
    assert not list((project / _DATA).rglob("TAG.md"))  # タグは書かない
    assert payload["index"]["outcome"] == "written"


def test_bury_without_values_leaves_loose_data_with_the_reason(tmp_path, monkeypatch):
    """#3501: ファイル 1 件の値を LLM に聞くのは ``tag`` も行う実行だけ。``bury`` だけでは理由を残して動かさない。"""
    project = _build(tmp_path, layout=True)
    code, envelope = _run(project, "bury", "data", monkeypatch, fake := _Fake())
    assert code == 0 and fake.specs == []
    kept = {item["path"]: item["reason"] for item in envelope["payload"]["bury"]["kept"]}
    assert kept["営業_売上.csv"] == kept["効率化_工数.txt"] == "awaiting_metadata"
    logged = {e["payload"]["path"] for e in _events(project, "bury") if e["event"] == "data_bury_kept"}
    assert {"営業_売上.csv", "効率化_工数.txt"} <= logged
    _run(project, "tag", "data", monkeypatch, _Fake())
    assert (project / _DATA / "営業_売上.csv").is_file() and not (project / _DATA / "WS1_営業").exists()


def test_bury_data_without_layout_moves_files_with_old_metadata_into_their_own_folders(tmp_path, monkeypatch):
    project = _build(tmp_path)
    _legacy(project, "営業_売上.csv", topic="売上")
    code, envelope = _run(project, "bury", "data", monkeypatch, fake := _Fake())
    assert code == 0 and fake.specs == []
    payload = envelope["payload"]
    assert set(payload) == {"target", "definition", "bury", "index"} and payload["bury"]["layout"] == "folder"
    assert (project / _DATA / "20260915_売上/営業_売上.csv").is_file()
    kept = {item["path"]: item["reason"] for item in payload["bury"]["kept"]}
    assert kept["効率化_工数.txt"] == "awaiting_metadata"
    result = CliRunner().invoke(cli, ["doberman", "bury", str(project), "--target", "data"])
    assert result.exit_code == 0 and "直置きのデータを、1 件ずつ日付と短い名前のフォルダへ移しました" in result.output


# ---------------------------------------------------------------------------
# host と子: 移動するのは誰か・子を起こすか
# ---------------------------------------------------------------------------


def _host(monkeypatch) -> list[list[str]]:
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
    calls: list[list[str]] = []
    monkeypatch.setattr(confinement, "reexec_confined", lambda argv, **_kw: calls.append(argv) or 0)
    return calls


def test_tag_on_host_neither_moves_nor_hands_off(tmp_path, monkeypatch):
    project = _build(tmp_path)
    before = _files(project)
    calls = _host(monkeypatch)
    code, _ = _run(project, "tag", "minutes", monkeypatch, _Fake())
    assert code == 0 and len(calls) == 1
    assert calls[0][:2] == ["doberman", "tag"] and "--bury-run" not in calls[0]
    assert _files(project) == before  # host は何も動かさず、受け渡しのファイルも作らない
    assert not (project / _HANDOFF).exists() and not (project / ".doggies/logs").exists()


def test_tag_child_run_kind_is_tag(tmp_path, monkeypatch):
    project = _build(tmp_path)
    _run(project, "tag", "minutes", monkeypatch, _Fake())
    assert len(_runs(project, "tag")) == 1 and not _runs(project, "patrol")
    started = [e["payload"] for e in _events(project, "tag") if e["event"] == "tag_started"]
    assert started[0] | {"role": "child", "target": "minutes", "bury_run": None} == started[0]


def test_bury_by_date_on_host_starts_no_child_and_no_llm(tmp_path, monkeypatch):
    project = _build(tmp_path)
    calls = _host(monkeypatch)
    for target in ("minutes", "work"):
        code, _ = _run(project, "bury", target, monkeypatch, fake := _Fake())
        assert code == 0 and calls == [] and fake.specs == []
    assert (project / _MINUTES / "202601" / _SALES).is_file() and (project / _WORK / "202601" / _LAST_WORK).is_dir()
    started = [e["payload"] for e in _events(project, "bury") if e["event"] == "bury_started"]
    assert started[0]["role"] == "host"


def test_bury_by_layout_on_host_reexecs_bury_without_moving(tmp_path, monkeypatch):
    project = _build(tmp_path, layout=True)
    before = _files(project)
    calls = _host(monkeypatch)
    code, _ = _run(project, "bury", "minutes", monkeypatch, _Fake())
    assert code == 0 and len(calls) == 1
    assert calls[0][:2] == ["doberman", "bury"] and "--bury-run" not in calls[0]
    assert _files(project) == before and not (project / _HANDOFF).exists()


def test_bury_child_run_kind_is_bury(tmp_path, monkeypatch):
    project = _build(tmp_path, layout=True)
    _run(project, "bury", "minutes", monkeypatch, _Fake())
    assert len(_runs(project, "bury")) == 1 and not _runs(project, "patrol")


# ---------------------------------------------------------------------------
# patrol = 段を patrol と同じ順に 1 つずつ行ったもの
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "layout", "order"),
    [
        ("minutes", False, ("bury", "tag")),
        ("work", False, ("bury", "tag")),
        ("minutes", True, ("tag", "bury")),
    ],
    ids=["minutes-by-date", "work-by-date", "minutes-by-layout"],
)
def test_steps_in_patrol_order_end_where_patrol_ends(tmp_path, monkeypatch, target, layout, order):
    patrolled = _build(tmp_path / "patrol", layout=layout)
    stepped = _build(tmp_path / "steps", layout=layout)
    code, envelope = _run(patrolled, "patrol", target, monkeypatch, _Fake())
    assert code == 0 and set(envelope["payload"]) >= _STEP_KEYS
    for verb in order:
        assert _run(stepped, verb, target, monkeypatch, _Fake())[0] == 0
    assert _work(stepped) == _work(patrolled)


# ---------------------------------------------------------------------------
# --dry-run と拒否
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("layout", [False, True], ids=["by-date", "by-layout"])
@pytest.mark.parametrize("verb", ["tag", "bury"])
@pytest.mark.parametrize("target", ["minutes", "work", "data"])
def test_dry_run_writes_nothing(tmp_path, monkeypatch, verb, target, layout):
    project = _build(tmp_path, layout=layout)
    before = _files(project)
    code, envelope = _run(project, verb, target, monkeypatch, fake := _Fake(), "--dry-run")
    assert code == 0 and fake.specs == []
    assert _files(project) == before
    payload = envelope["payload"]
    assert payload["index"]["outcome"] == "dry_run"
    assert set(payload) & _STEP_KEYS == {verb}


@pytest.mark.parametrize("verb", ["patrol", "tag", "bury"])
@pytest.mark.parametrize("target", ["minutes", "work", "data"])
def test_rejected_definition_writes_nothing_and_fails(tmp_path, monkeypatch, verb, target):
    project = _build(tmp_path, layout=True)
    definition = project / f".doggies/doberman/definitions/{target}.md"
    definition.parent.mkdir(parents=True)
    definition.write_text("---\nfields: []\nwrite_to: x\n---\n", encoding="utf-8")
    before = _files(project)
    code, envelope = _run(project, verb, target, monkeypatch, fake := _Fake())
    assert code == 1 and fake.specs == [] and _files(project) == before
    assert envelope["payload"]["definition"]["outcome"] == "rejected"


@pytest.mark.parametrize("verb", ["patrol", "tag", "bury"])
@pytest.mark.parametrize("target", ["minutes", "data"])
def test_rejected_layout_writes_nothing_and_fails(tmp_path, monkeypatch, verb, target):
    project = _build(tmp_path)
    folder = _MINUTES if target == "minutes" else _DATA
    (project / folder / "MAINTENANCE.md").write_text("---\nfolders: [\n---\n", encoding="utf-8")
    before = _files(project)
    code, envelope = _run(project, verb, target, monkeypatch, fake := _Fake())
    assert code == 1 and fake.specs == [] and _files(project) == before
    assert envelope["payload"]["maintenance"]["outcome"] == "rejected"
    result = CliRunner().invoke(cli, ["doberman", verb, str(project), "--target", target])
    assert result.exit_code == 1 and "MAINTENANCE.md を使えません" in result.output


# ---------------------------------------------------------------------------
# 人向けの表示と doctor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["minutes", "work", "data"])
@pytest.mark.parametrize("verb", ["tag", "bury"])
def test_human_output_shows_only_the_step_done(tmp_path, monkeypatch, verb, target):
    project = _build(tmp_path, layout=target == "data")
    for module in (minutes_tags, work_tags, data_tags, bury):
        monkeypatch.setattr(module, "resolve", _Fake().resolve)
    result = CliRunner().invoke(cli, ["doberman", verb, str(project), "--target", target])
    assert result.exit_code == 0, result.output
    assert "目次を書き込みました" in result.output
    assert ("移動しました" in result.output) == (verb == "bury" and target != "data")


def test_doctor_reads_tag_and_bury_runs(tmp_path, monkeypatch):
    """AC-12（一部）: ``tag``・``bury`` の実行と、その開始のイベント・しまわなかったことを読む。"""
    project = _build(tmp_path)
    _run(project, "tag", "minutes", monkeypatch, _Fake())
    _run(project, "bury", "data", monkeypatch, _Fake())
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(result.output)["runs"]
    kinds = {run["run_kind"]: {entry["event"]: entry for entry in run["events"]} for run in runs}
    assert set(kinds) == {"bury", "tag"}
    buried, tagged = kinds["bury"], kinds["tag"]
    assert buried["bury_started"] | {"target": "data", "role": "child"} == buried["bury_started"]
    assert buried["data_bury_completed"] | {"layout": "folder", "mode": "apply"} == buried["data_bury_completed"]
    assert tagged["tag_started"]["target"] == "minutes" and "minutes_tag_settled" in tagged
    assert all(run["failures"] == [] for run in runs)


def test_3596_bury_leaves_one_turn_metrics_per_judgement(tmp_path, monkeypatch):
    """#3596: 判断の 1 回ごとに ``turn_metrics`` が 1 件（stage ``patrol``）。"""
    project = _build(tmp_path, layout=True)
    code, _ = _run(project, "bury", "minutes", monkeypatch, fake := _Fake())
    metrics = [event for event in _events(project, "bury") if event["event"] == "turn_metrics"]
    assert code == 0 and len(fake.specs) == 3
    assert [event["stage"] for event in metrics] == ["patrol"] * 3
