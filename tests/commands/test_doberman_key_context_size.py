"""基本文脈の字数と整理の手順（#3677）。

charter.md・stakeholders.md の合計を指示文と同じ数え方で数え、会話の前置と ``sniff`` に同じ数を出す。
合計が文字数上限を超えた会話の最初のターンにだけ整理の手順を前置し、自動の更新案には字数だけを出す。書き込みは拒まない。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import context_files, doctor, procedures
from doggies.commands.doberman.stages import ALL_STAGES
from doggies.commands.doberman.context_files import key_context_size
from doggies.commands.doberman.turn_context import _build_turn_prompt
from doggies.services.runlog import RunLog
from tests.prompt_length import count

_TIDY = procedures.TIDY_KEY_CONTEXT.splitlines()[0]
_CREATE = procedures.CREATE_KEY_CONTEXT.splitlines()[0]
_OVER = "文字数上限を超えています"


def _project(tmp_path: Path, charter: int | str, stakeholders: int | str = 0, *, team: str | None = None) -> Path:
    """``charter``・``stakeholders`` が数なら、その字数のひらがなで書く。"""
    context = tmp_path / "0_KeyContext"
    context.mkdir(parents=True, exist_ok=True)
    for name, body in (("charter.md", charter), ("stakeholders.md", stakeholders)):
        (context / name).write_text("あ" * body if isinstance(body, int) else body, encoding="utf-8")
    if team is not None:
        (context / "team.md").write_text(team, encoding="utf-8")
    return tmp_path


def test_first_turn_shows_sizes_without_tidy_under_the_line(tmp_path: Path):
    """AC-1: 3,000 字と 1,000 字なら、ファイル別の字数・合計・文字数上限が載り、超過の表示と整理の手順は無い。"""
    prompt = _build_turn_prompt("依頼", _project(tmp_path, 3000, 1000), None)
    assert "charter.md 3,000 字・stakeholders.md 1,000 字、合計 4,000 字（文字数上限は 5,000 字）" in prompt
    assert _OVER not in prompt and _TIDY not in prompt
    assert prompt.index("# 基本文脈の字数") < prompt.index("# 依頼")


@pytest.mark.parametrize(("charter", "over"), [(4000, False), (4001, True)], ids=["5000", "5001"])
def test_tidy_procedure_only_over_the_line(tmp_path: Path, charter: int, over: bool):
    """AC-2: 合計 5,000 字では超過の表示が無く、5,001 字では超過の表示と整理の手順が有る。"""
    prompt = _build_turn_prompt("依頼", _project(tmp_path, charter, 1000), None)
    assert (_OVER in prompt) is over
    assert (_TIDY in prompt) is over


def test_count_matches_prompt_length_and_skips_team(tmp_path: Path):
    """AC-3: 英単語・全角の英数字・全角の空白・改行を含む本文で、指示文の数え方と一致し、team.md は含まない。"""
    charter = "# Charter\nkey_context v2 ＡＢＣ１２３　全角の空白\n\n改行 と half width 42\n"
    stakeholders = "- 青木 一（PM）: decision maker\n"
    measured = key_context_size(_project(tmp_path, charter, stakeholders, team="# 自社\n" + "い" * 500))
    assert measured["files"] == {"charter.md": count(charter), "stakeholders.md": count(stakeholders)}
    assert measured["total"] == count(charter) + count(stakeholders)
    assert context_files.count_chars(charter) == count(charter)


def test_write_over_the_line_is_saved(tmp_path: Path):
    """AC-7: 書き込み後の合計が 5,000 字を超えても拒否されず、保存される。"""
    project = _project(tmp_path, 4000, 0)
    (project / "0_KeyContext" / "stakeholders.md").unlink()
    result = context_files.operate(
        project, command="write", path="stakeholders.md", expected="missing", text="い" * 2000
    )
    assert result["ok"] and result["changed"]
    assert key_context_size(project)["over"] is True


def test_runlog_and_doctor_know_the_sizes(tmp_path: Path):
    """AC-8: RunLog にファイル別の字数・合計・超過が残り、doctor doberman がその語彙を写す。"""
    project = _project(tmp_path, 4001, 1000)
    with RunLog(cwd=project, dog="doberman", run_kind="chat") as log:
        _build_turn_prompt("依頼", project, None)
    raw = [json.loads(line) for line in (log.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    (logged,) = [record["payload"] for record in raw if record["event"] == "key_context_size"]
    expected = {
        "files": ["charter.md", "stakeholders.md"],
        "chars": [4001, 1000],
        "total": 5001,
        "limit": 5000,
        "state": "over",
        "turn": "first",
        "procedure": "tidy",
    }
    assert {key: logged[key] for key in expected} == expected
    (entry,) = [e for e in doctor.inspect_run(project, log.dir)["events"] if e["event"] == "key_context_size"]
    assert {key: entry[key] for key in expected} == expected


def test_reframe_prompt_grows_at_most_400(tmp_path: Path):
    """AC-10: 指示文の増分は着手時点の main（2,477 字）から 400 字以内。"""
    (reframe,) = [spec for spec in ALL_STAGES if spec.name == "doberman-reframe"]
    assert count(reframe.system_prompt) - 2477 <= 400


def test_proposal_turn_shows_sizes_without_tidy(tmp_path: Path):
    """AC-17: 自動の更新案のターンでは、5,001 字でも字数と超過の表示だけで、整理の手順は無い。"""
    prompt = _build_turn_prompt("案", _project(tmp_path, 4001, 1000), None, with_procedures=False)
    assert "合計 5,001 字" in prompt and _OVER in prompt
    assert _TIDY not in prompt


def test_continued_turn_shows_sizes_only(tmp_path: Path):
    """続きのターンは本文と手順を前置せず、書き換えた後の字数だけを受け取る（意思決定 #2）。"""
    prompt = _build_turn_prompt("続き", _project(tmp_path, 4001, 1000), "session-1")
    assert "### charter.md" not in prompt and _TIDY not in prompt
    assert "合計 5,001 字" in prompt and _OVER in prompt


def test_unreadable_file_is_named_not_counted(tmp_path: Path):
    """読めなかったファイルは 0 字に丸めず、名前を残し、doctor が失敗に数える（意思決定 #4）。"""
    project = _project(tmp_path, 100, 0)
    (project / "0_KeyContext" / "stakeholders.md").write_bytes(b"\xff\xfe\xfa")
    with RunLog(cwd=project, dog="doberman", run_kind="chat") as log:
        prompt = _build_turn_prompt("依頼", project, None)
    assert "読めなかったファイル: stakeholders.md" in prompt
    report = doctor.inspect_run(project, log.dir)
    (entry,) = [e for e in report["events"] if e["event"] == "key_context_size"]
    assert entry["unreadable"] == ["stakeholders.md"]


@pytest.mark.parametrize(("charter", "over"), [(4000, False), (4001, True)], ids=["5000", "5001"])
def test_sniff_reports_the_same_sizes(tmp_path: Path, charter: int, over: bool):
    """AC-18: sniff --json にファイル別の字数・合計・文字数上限が載り、超過は 5,000 字で偽・5,001 字で真。"""
    project = _project(tmp_path, charter, 1000, team="い" * 300)
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(project), "--json"])
    assert result.exit_code == 0, result.output
    (envelope,) = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    sized = envelope["payload"]["key_context"]
    assert sized == {
        "files": {"charter.md": charter, "stakeholders.md": 1000},
        "total": charter + 1000,
        "limit": 5000,
        "over": over,
        "unreadable": [],
    }
    assert f"合計 {charter + 1000:,} 字" in _build_turn_prompt("依頼", project, None)


@pytest.mark.parametrize(
    ("present", "expected"),
    [
        ((), "create"),
        (("charter.md",), "create"),
        (("stakeholders.md",), "create"),
        (("team.md",), "create"),
        (("charter.md", "stakeholders.md"), "none"),
        (("Charter.md", "Stakeholder一覧.md"), "none"),
    ],
    ids=["none", "charter_only", "stakeholders_only", "team_only", "both", "aliases"],
)
def test_create_rules_only_when_a_file_is_missing(tmp_path: Path, present: tuple[str, ...], expected: str):
    """Issue #296: 新規作成の決まりは、片方でも無い会話の最初のターンにだけ載り、RunLog と doctor に残る。"""
    (tmp_path / "0_KeyContext").mkdir()
    for name in present:
        (tmp_path / "0_KeyContext" / name).write_text("本文\n", encoding="utf-8")
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="chat") as log:
        prompt = _build_turn_prompt("依頼", tmp_path, None)
    assert (_CREATE in prompt) is (expected == "create")
    assert prompt.endswith("# 依頼\n依頼")
    (entry,) = [e for e in doctor.inspect_run(tmp_path, log.dir)["events"] if e["event"] == "key_context_size"]
    assert (entry["turn"], entry["procedure"]) == ("first", expected)


def test_create_rules_stay_out_of_other_turns(tmp_path: Path):
    """Issue #296: ファイルが無くても、続きのターンと自動の更新案には新規作成の決まりを載せない。"""
    assert _build_turn_prompt("続き", tmp_path, "session-1") == "続き"
    assert _build_turn_prompt("案", tmp_path, None, with_procedures=False) == "案"


def test_unreadable_file_is_not_missing(tmp_path: Path):
    """Issue #296: 読めないだけのファイルを「まだ無い」と扱って、作り直しを促さない。"""
    project = _project(tmp_path, 100, 0)
    (project / "0_KeyContext" / "stakeholders.md").write_bytes(b"\xff\xfe\xfa")
    assert _CREATE not in _build_turn_prompt("依頼", project, None)


def test_tidy_comes_before_create(tmp_path: Path):
    """Issue #296: 上限を超え、もう片方が無いときは、整理の手順だけを載せる。"""
    project = _project(tmp_path, 5001)
    (project / "0_KeyContext" / "stakeholders.md").unlink()
    prompt = _build_turn_prompt("依頼", project, None)
    assert _TIDY in prompt and _CREATE not in prompt
