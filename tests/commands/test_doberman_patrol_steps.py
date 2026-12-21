"""``doberman patrol`` の工程の指定 ``--sniff``・``--bury``・``--tag``・``--index``（Issue #334、Issue #336）。

実 LLM は呼ばない（``test_doberman_tag_bury`` の偽の backend と案件の作り方を使う）。矛盾した指定と、Issue #336 で
無くした入口（独立した動詞 ``sniff``・``tag``・``bury`` と ``--dry-run``）は、何も書く前に拒否する。``--index`` は
全対象の目次だけを作り直し、1 つ作れなくても残りの結果を返す。工程ごとの細かい挙動は ``test_doberman_sniff``・
``test_doberman_tag_bury`` と、``patrol --target`` の各テストが固定している。
"""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import bury, data_tags, doctor, minutes_bury, minutes_tags, sniff, stages, work_tags
from doggies.commands.session_lock import acquire_patrol_lock
from doggies.services import confinement
from tests.commands.test_doberman_sniff import _tag_problems
from tests.commands.test_doberman_tag_bury import _MINUTES, _WORK, _build, _events, _Fake, _files, _host, _runs

_INDEX = Path(".doggies/index")
_STATE = Path(".doggies/doberman")
_ORDER = ["minutes", "work", "routine", "data"]


@pytest.fixture(autouse=True)
def _fixed(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 2, 15))
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")


def _forbid_llm(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("must not call an LLM")

    for module in (minutes_tags, work_tags, data_tags, bury):
        monkeypatch.setattr(module, "resolve", forbidden)


def _forbid_child(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("must not start a confined child")

    monkeypatch.setattr(confinement, "reexec_confined", forbidden)


def _invoke(project: Path, *args: str) -> tuple[int, list[dict], str]:
    result = CliRunner().invoke(cli, ["doberman", *args[:1], str(project), *args[1:]])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines, result.output


def _patrol(project: Path, *args: str) -> tuple[int, dict]:
    code, lines, output = _invoke(project, "patrol", *args, "--json")
    assert lines, output
    return code, lines[-1]


def _with_llm(monkeypatch) -> _Fake:
    fake = _Fake()
    for module in (minutes_tags, work_tags, data_tags, bury):
        monkeypatch.setattr(module, "resolve", fake.resolve)
    return fake


def _index(project: Path) -> tuple[int, dict[str, dict]]:
    code, envelope = _patrol(project, "--index")
    assert envelope["event"] == "patrol_index_completed"
    indexes = envelope["payload"]["indexes"]
    assert [item["target"] for item in indexes] == _ORDER
    assert all({"target", "path", "outcome", "reason", "failed"} <= set(item) for item in indexes)
    assert envelope["level"] == ("error" if code else "info")
    return code, {item["target"]: item for item in indexes}


# ---------------------------------------------------------------------------
# AC-1: 指定は 1 つだけ。矛盾した指定は何も書く前に拒否する
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--sniff", "--tag"], "--sniff と --tag は同時に使えません"),
        (["--bury", "--tag", "--target", "minutes"], "--bury と --tag は同時に使えません"),
        (["--all", "--index"], "--all と --index は同時に使えません"),
        (["--index", "--due"], "--index と --due は同時に使えません"),
        (["--tag", "--auto", "--target", "minutes"], "--tag と --auto は同時に使えません"),
        (["--sniff", "--stopped"], "--sniff と --stopped は同時に使えません"),
        (["--sniff", "--bury", "--tag", "--index"], "--sniff と --bury と --tag と --index は同時に使えません"),
        (["--index", "--target", "work"], "--index と --target は併せて使えません"),
        (["--index", "--limit", "0"], "--index と --limit は併せて使えません"),
        (["--index", "--progress"], "--index と --progress は併せて使えません"),
        (["--index", "--all-target", "work"], "--index と --all-target は併せて使えません"),
        (["--sniff", "--limit", "5"], "--sniff と --limit は併せて使えません"),
        (["--sniff", "--dry-run"], "--dry-run は無くなりました"),
        (["--sniff", "--progress"], "--progress は --json と併せて使います"),
        (["--tag", "--target", "minutes", "--dry-run"], "--dry-run は無くなりました"),
        (["--target", "minutes", "--dry-run"], "--dry-run は無くなりました"),
        (["--target", "minutes", "--dry-run", "--json"], "--dry-run は無くなりました"),
        (["--target", "minutes", "--unknown"], "No such option: --unknown"),
        (["--tag", "--target", "minutes", "--progress"], "--tag と --progress は併せて使えません"),
        (["--tag", "--target", "minutes", "--bury-run", "x"], "--tag と --bury-run は併せて使えません"),
        (["--bury", "--target", "minutes", "--judge-limit", "3"], "--bury と --judge-limit は併せて使えません"),
        (["--all", "--progress"], "--all と --progress は併せて使えません"),
        (["--tag"], "--tag には --target を指定してください"),
        (["--bury"], "--bury には --target を指定してください"),
        (["--target", "minutes", "--progress"], "--progress は --sniff --json と併せて使います"),
    ],
)
def test_ac1_contradictory_options_are_refused_before_anything_is_written(tmp_path, monkeypatch, args, message):
    project = _build(tmp_path)
    before = _files(project)
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
    _forbid_child(monkeypatch)
    _forbid_llm(monkeypatch)
    code, _, output = _invoke(project, "patrol", *args)
    assert code == 2, output
    assert message in output
    assert _files(project) == before and not (project / ".doggies").exists()


def test_ac2_dry_run_is_refused_with_the_way_to_sniff_instead(tmp_path, monkeypatch):
    """無くした ``--dry-run`` は整備を始めず、調べるだけの指定を案内する。``--json`` なら同じ文を error の行で返す。"""
    project = _build(tmp_path)
    before = _files(project)
    _forbid_llm(monkeypatch)
    code, lines, output = _invoke(project, "patrol", "--target", "minutes", "--dry-run", "--json")
    assert code == 2 and "patrol --sniff [--target <対象>]" in output and "--bury-run" not in output
    assert [line["event"] for line in lines] == ["error"]
    assert _files(project) == before and not (project / ".doggies").exists()


def test_ac1_help_lists_the_step_options():
    result = CliRunner().invoke(cli, ["doberman", "patrol", "--help"])
    assert result.exit_code == 0, result.output
    options = result.output.split("Options:")[1]
    for option in ("--sniff", "--bury", "--tag", "--index", "--all", "--due", "--auto", "--stopped"):
        assert option in options
    assert "--bury-run" not in options and "--all-target" not in options
    assert "--dry-run" not in options  # Issue #336: 調べるだけは --sniff に一本化した
    # 以前の書き方の直し方を、1 行ずつ読める形で出す
    assert "doberman sniff [--target <対象>] → patrol --sniff [--target <対象>]\n" in result.output
    assert "doberman tag --target <対象> → patrol --tag --target <対象>\n" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["sniff"],
        ["sniff", "--json"],
        ["sniff", "--target", "minutes", "--json", "--progress"],
        ["tag", "--target", "minutes"],
        ["tag", "--target", "minutes", "--limit", "0", "--json"],
        ["tag", "--target", "work", "--dry-run"],
        ["bury", "--target", "minutes"],
        ["bury", "--target", "data", "--limit", "5", "--backend", "claude", "--json"],
        ["bury", "--target", "minutes", "--dry-run"],
    ],
    ids=lambda args: " ".join(args),
)
def test_ac2_removed_verbs_are_refused_before_anything_is_written(tmp_path, monkeypatch, args):
    """Issue #336 AC-2: 無くした動詞は別名も残さない。整備にも調査にも読み替えず、何も書かずに止まる。"""
    project = _build(tmp_path)
    before = _files(project)
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
    _forbid_child(monkeypatch)
    _forbid_llm(monkeypatch)
    code, lines, output = _invoke(project, *args)
    assert code == 2, output
    assert f"No such command '{args[0]}'" in output and lines == []
    assert _files(project) == before and not (project / ".doggies").exists()


# ---------------------------------------------------------------------------
# AC-2: --sniff は調べるだけで、RunLog のほかに何も書かない
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [[], ["--target", "work"]], ids=["all", "one_target"])
def test_ac2_sniff_option_reports_plans_and_problems_and_writes_nothing(tmp_path, monkeypatch, extra):
    project = _build(tmp_path)
    ids = _tag_problems(project)
    shutil.rmtree(project / ".doggies/logs")
    before = _files(project)
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
    _forbid_child(monkeypatch)
    _forbid_llm(monkeypatch)
    code, new = _patrol(project, "--sniff", *extra)
    assert code == 0 and new["event"] == "sniff_completed"
    assert set(new["payload"]["sniff"]) == ({"work"} if extra else {"minutes", "work", "data"})
    work = new["payload"]["sniff"]["work"]
    assert work["movable"] >= 1 and work["incomplete"] >= 1  # しまう予定と未整備の件数
    assert work["mismatched"] == 1 and work["duplicates"][0]["id"] == ids["dup"]
    assert work["broken_links"][0]["target"] == ids["gone"]
    assert _files(project) == before  # 台帳・確認の記録・目次・タグのどれも書かない
    assert not (project / _STATE / "patrol.json").exists() and not (project / _STATE / "patrol-check.json").exists()
    assert len(_runs(project, "sniff")) == 1 and not _runs(project, "patrol")


def test_ac2_sniff_option_streams_progress(tmp_path):
    project = _build(tmp_path)
    code, lines, output = _invoke(project, "patrol", "--sniff", "--json", "--progress")
    assert code == 0, output
    assert [line["event"] for line in lines] == [
        "sniff_unreviewed",
        "sniff_counted",
        "sniff_counted",
        "sniff_counted",
        "sniff_completed",
    ]


# ---------------------------------------------------------------------------
# AC-3: 各工程の差分は表のとおり
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["minutes", "work", "data"])
@pytest.mark.parametrize("verb", ["bury", "tag"])
def test_ac3_step_option_reports_its_step_and_keeps_the_step_name_in_the_runlog(tmp_path, monkeypatch, verb, target):
    """工程の指定は、その工程と目次だけを結果に持つ。完了のイベントと実行の種類は工程の名前のまま（Issue #336）。"""
    project = _build(tmp_path)
    _with_llm(monkeypatch)
    code, envelope = _patrol(project, f"--{verb}", "--target", target)
    assert code == 0 and envelope["event"] == f"{verb}_completed"
    assert set(envelope["payload"]) == {"target", verb, "index"}
    assert len(_runs(project, verb)) == 1 and not _runs(project, "patrol")
    started = [e["payload"] for e in _events(project, verb) if e["event"] == f"{verb}_started"]
    assert started and started[0] | {"target": target, "mode": "apply"} == started[0]


def test_ac3_bury_moves_without_tags_and_tag_tags_without_moving(tmp_path, monkeypatch):
    project = _build(tmp_path)
    fake = _with_llm(monkeypatch)
    code, envelope = _patrol(project, "--bury", "--target", "minutes")
    assert code == 0 and fake.specs == []
    assert len(envelope["payload"]["bury"]["moved"]) == 2 and envelope["payload"]["index"]["outcome"] == "written"
    moved = sorted(path.name for path in (project / _MINUTES / "202601").iterdir())
    assert len(moved) == 2 and not any(
        path.read_text(encoding="utf-8").startswith("---") for path in (project / _MINUTES).rglob("*.md")
    )
    places = sorted(path.relative_to(project).as_posix() for path in (project / _MINUTES).rglob("*.md"))
    code, envelope = _patrol(project, "--tag", "--target", "minutes", "--limit", "2")
    assert code == 0 and set(fake.specs) == {stages.DOBERMAN_TAG_MINUTES}
    assert envelope["payload"]["tag"] | {"limit": 2, "written": 2, "remaining": 1} == envelope["payload"]["tag"]
    assert sorted(path.relative_to(project).as_posix() for path in (project / _MINUTES).rglob("*.md")) == places


def _copied_work(project: Path) -> Path:
    """目次に載った作業を写し、同じ ID のタグを 2 か所にする（元は目次で決まるので、タグの段なら付け直す）。"""
    source = project / _WORK / "20260205_1000_提案書"
    copy = project / _WORK / "20260206_1000_提案書の写し"
    shutil.copytree(source, copy)
    return copy


def test_ac3_index_rebuilds_every_index_and_nothing_else(tmp_path, monkeypatch):
    project = _build(tmp_path)
    _with_llm(monkeypatch)
    for target in ("minutes", "work", "data"):
        assert _patrol(project, "--tag", "--target", target)[0] == 0
    _tag_problems(project)  # ルーチンとその目次、決められない重複、切れた参照
    copy = _copied_work(project)
    copied = f"{_WORK.as_posix()}/{copy.name}/"
    before = {path: data for path, data in _files(project).items() if not path.startswith(".doggies/")}
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
    _forbid_child(monkeypatch)
    _forbid_llm(monkeypatch)
    monkeypatch.setattr(sniff, "collect", lambda *_a, **_k: pytest.fail("no full sniff before a step"))
    # 目次だけの依頼は、タグの段を通らない（同じ ID の付け直しは目次の段が行う）。
    monkeypatch.setattr(work_tags.tags, "tag_units", lambda *_a, **_k: pytest.fail("no tag step for --index"))

    code, indexes = _index(project)

    assert code == 0 and not any(item["failed"] for item in indexes.values())
    assert indexes["work"]["outcome"] == "written"
    assert {item["outcome"] for item in indexes.values()} <= {"written", "unchanged"}
    for target, item in indexes.items():
        assert item["path"] == f".doggies/index/{target}/ALL_INDEX.md" and (project / item["path"]).is_file()
    assert indexes["work"]["broken_links"] and "routines" not in indexes["work"]
    # 移動もタグの補完もしない。書くのは、写しに残った同じ ID の付け直しだけ（元を決められる状態を保つ）。
    assert [item["path"] for item in indexes["work"]["reissued"]] == [copied]
    assert indexes["minutes"]["reissued"] == indexes["data"]["reissued"] == [] and "reissued" not in indexes["routine"]
    after = {path: data for path, data in _files(project).items() if not path.startswith(".doggies/")}
    changed = {path for path in before | after if before.get(path) != after.get(path)}
    assert changed == {f"{copied}TAG.md"}
    names = {event["event"] for event in _events(project, "patrol-index")}
    assert {"patrol_index_started", "patrol_index_completed", "work_index_written", "routine_index_written"} <= names
    assert not {name for name in names if "buried" in name or name.endswith(("_tag_settled", "_tagged"))}
    assert not (project / _STATE / "patrol.json").exists() and not (project / _STATE / "patrol-check.json").exists()
    assert len(_runs(project, "patrol-index")) == 1  # 1 回の依頼 = 1 つの実行

    code, indexes = _index(project)
    assert code == 0 and {item["outcome"] for item in indexes.values()} == {"unchanged"}
    assert indexes["work"]["reissued"] == []


def test_ac3_index_keeps_the_old_index_when_an_id_cannot_be_reissued(tmp_path, monkeypatch):
    """同じ ID を付け直せなかった目次は書き直さない（前の目次で、次の実行でも元を決められる）。残りは続ける。"""
    project = _build(tmp_path)
    _with_llm(monkeypatch)
    for target in ("minutes", "work", "data"):
        assert _patrol(project, "--tag", "--target", target)[0] == 0
    copy = _copied_work(project)
    copied = f"{_WORK.as_posix()}/{copy.name}/"
    index = project / _INDEX / "work/ALL_INDEX.md"
    before, tag = index.read_bytes(), (copy / "TAG.md").read_bytes()
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)

    def denied(*_args, **_kwargs):
        raise PermissionError("denied")

    with monkeypatch.context() as fault:
        fault.setattr(work_tags.tags, "_write", denied)
        code, indexes = _index(project)
        shown, _, output = _invoke(project, "patrol", "--index")

    assert code == 1 and shown == 1 and "新しい ID を付けられなかった" in output
    work = indexes["work"]
    assert work["outcome"] == "reissue_failed" and work["failed"] and work["reason"] == "tag_id_reissue_failed"
    assert [item["path"] for item in work["reissue_failed"]] == [copied] and work["reissued"] == []
    assert index.read_bytes() == before and (copy / "TAG.md").read_bytes() == tag
    assert not any(indexes[name]["failed"] for name in ("minutes", "routine", "data"))
    names = [event["event"] for event in _events(project, "patrol-index")]
    assert "work_tag_id_reissue_failed" in names and "data_index_written" in names

    code, indexes = _index(project)  # 書けるようになれば、前の目次と照らして写しだけを付け直す
    assert code == 0 and [item["path"] for item in indexes["work"]["reissued"]] == [copied]
    assert indexes["work"]["duplicates"] == []


def test_a_failed_reissue_fails_the_tag_step_too(tmp_path, monkeypatch):
    project = _build(tmp_path)
    _with_llm(monkeypatch)
    assert _patrol(project, "--tag", "--target", "work")[0] == 0
    _copied_work(project)
    before = (project / _INDEX / "work/ALL_INDEX.md").read_bytes()
    original = work_tags.tags._reissue
    monkeypatch.setattr(work_tags.tags, "_reissue", lambda *_a, **_k: None)

    code, envelope = _patrol(project, "--tag", "--target", "work")

    assert code == 1 and envelope["payload"]["index"]["outcome"] == "reissue_failed"
    assert (project / _INDEX / "work/ALL_INDEX.md").read_bytes() == before
    monkeypatch.setattr(work_tags.tags, "_reissue", original)
    assert _patrol(project, "--tag", "--target", "work")[0] == 0


def test_ac3_index_keeps_going_when_one_index_cannot_be_written(tmp_path):
    project = _build(tmp_path)
    mine = project / _INDEX / "minutes/ALL_INDEX.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# 人が書いた目次\n", encoding="utf-8")

    code, indexes = _index(project)

    assert code == 1
    assert indexes["minutes"] | {"outcome": "refused_unmarked", "failed": True} == indexes["minutes"]
    assert indexes["minutes"]["reason"] == "index_not_generated_by_doggies"
    assert mine.read_text(encoding="utf-8") == "# 人が書いた目次\n"
    assert indexes["work"]["outcome"] == indexes["data"]["outcome"] == "written"
    assert indexes["routine"]["outcome"] == "no_routines" and not indexes["routine"]["failed"]
    completed = next(e["payload"] for e in _events(project, "patrol-index") if e["event"] == "patrol_index_completed")
    assert completed["failed"] == ["minutes"] and "minutes:refused_unmarked" in completed["outcomes"]

    code, _, output = _invoke(project, "patrol", "--index")
    assert code == 1 and "doggies が作ったものではない" in output and "作業の目次:" in output


def test_ac3_index_returns_the_routine_index_when_work_raises(tmp_path, monkeypatch):
    project = _build(tmp_path)
    _tag_problems(project)
    (project / _INDEX / "routine/ALL_INDEX.md").unlink()

    def broken(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(work_tags, "scan", broken)
    code, indexes = _index(project)

    assert code == 1
    assert indexes["work"] == {
        "target": "work",
        "path": ".doggies/index/work/ALL_INDEX.md",
        "outcome": "error",
        "reason": "PermissionError",
        "failed": True,
    }  # 例外で止まった対象は、目次の件数も付け直しも持たない
    # ルーチンの目次は作業より先に書かれ、単独の作り直しがそれを確かめる。
    assert indexes["routine"]["outcome"] in ("written", "unchanged") and not indexes["routine"]["failed"]
    assert (project / _INDEX / "routine/ALL_INDEX.md").is_file()
    assert indexes["minutes"]["outcome"] == indexes["data"]["outcome"] == "written"
    failed = [e["payload"] for e in _events(project, "patrol-index") if e["event"] == "patrol_index_target_failed"]
    assert failed and failed[0] | {"target": "work", "reason": "PermissionError"} == failed[0]


def test_ac3_index_returns_the_routine_index_when_the_work_layout_is_rejected(tmp_path):
    project = _build(tmp_path)
    _tag_problems(project)
    (project / _INDEX / "routine/ALL_INDEX.md").unlink()
    (project / _WORK / "MAINTENANCE.md").write_text("---\nfolders: [\n---\n", encoding="utf-8")

    code, indexes = _index(project)

    assert code == 1
    assert indexes["work"] | {"outcome": "skipped", "reason": "maintenance_rejected", "failed": True} == indexes["work"]
    assert not (project / _INDEX / "work").exists()
    assert indexes["routine"]["outcome"] == "written" and indexes["minutes"]["outcome"] == "written"
    code, _, output = _invoke(project, "patrol", "--index")
    assert code == 1 and "MAINTENANCE.md" in output


def test_ac3_index_reports_missing_folders_without_failing(tmp_path):
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20260201_0900_今月.md").write_text("# 今月\n", encoding="utf-8")

    code, indexes = _index(tmp_path)

    assert code == 0
    assert {target: item["outcome"] for target, item in indexes.items()} == {
        "minutes": "written",
        "work": "work_dir_missing",
        "routine": "no_routines",
        "data": "data_dir_missing",
    }


# ---------------------------------------------------------------------------
# AC-4: 共通の処理を使い、子の起動・排他・診断を保つ
# ---------------------------------------------------------------------------


def test_ac4_the_step_option_starts_a_confined_child_with_the_same_option(tmp_path, monkeypatch):
    project = _build(tmp_path)
    before = _files(project)
    calls = _host(monkeypatch)
    args = ["patrol", "--tag", "--target", "minutes", "--limit", "5", "--backend", "codex", "--json"]
    code, _, output = _invoke(project, *args)
    assert code == 0, output
    assert calls == [
        ["doberman", "patrol", confinement.PROJECT_PLACEHOLDER, "--tag"]
        + ["--target", "minutes", "--limit", "5", "--backend", "codex", "--json"]
    ]
    from tests.commands.test_doberman_tag_bury import _only_catalog_added

    _only_catalog_added(project, before)


def test_ac4_the_child_started_by_the_option_runs_the_tag_step(tmp_path, monkeypatch):
    """host が起こす子の argv を、そのまま confined の中として走らせる。"""
    project = _build(tmp_path)
    fake = _with_llm(monkeypatch)
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
    child: dict = {}

    def reexec(argv, **kwargs):
        argv = [str(project) if part == confinement.PROJECT_PLACEHOLDER else part for part in argv]
        monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
        result = CliRunner().invoke(cli, argv)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
        child.update(output=result.output, hydrate=kwargs["hydrate_globs"])
        return result.exit_code

    monkeypatch.setattr(confinement, "reexec_confined", reexec)
    code, _, output = _invoke(project, "patrol", "--tag", "--target", "minutes", "--json")
    assert code == 0, output
    envelope = json.loads(child["output"].splitlines()[-1])
    assert envelope["event"] == "tag_completed" and envelope["payload"]["tag"]["written"] == 3
    assert set(fake.specs) == {stages.DOBERMAN_TAG_MINUTES} and child["hydrate"]
    started = [e["payload"] for e in _events(project, "tag") if e["event"] == "tag_started"]
    assert len(_runs(project, "tag")) == 1 and started[0]["role"] == "child"
    assert not (project / _MINUTES / "202601").exists()  # host も子も移動しない


def test_ac4_index_does_not_take_the_patrol_lock(tmp_path):
    """一括整備の実行中でも目次は作り直せる（1 対象の tag・bury と同じ扱い）。"""
    project = _build(tmp_path)
    with acquire_patrol_lock(project):
        code, indexes = _index(project)
    assert code == 0 and indexes["minutes"]["outcome"] == "written"


def test_ac4_doctor_reads_index_runs(tmp_path, monkeypatch):
    project = _build(tmp_path)
    assert _index(project)[0] == 0
    monkeypatch.setattr(work_tags, "scan", lambda *_a, **_k: (_ for _ in ()).throw(OSError("x")))
    assert _index(project)[0] == 1
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = [run for run in json.loads(result.output)["runs"] if run["run_kind"] == "patrol-index"]
    assert len(runs) == 2
    failed, clean = runs  # 新しい順
    assert clean["failures"] == []
    events = {entry["event"]: entry for entry in failed["events"]}
    assert events["patrol_index_started"]["targets"] == _ORDER
    assert (
        events["patrol_index_target_failed"] | {"target": "work", "reason": "OSError"}
        == events["patrol_index_target_failed"]
    )
    assert events["patrol_index_completed"]["failed"] == ["work"]
    assert failed["failures"]
    assert {"patrol_index_started", "patrol_index_target_failed", "patrol_index_completed"} <= set(doctor._VOCABULARY)
    assert "patrol-index" in doctor._RUN_KINDS and "patrol --index" in (doctor.__doc__ or "")
