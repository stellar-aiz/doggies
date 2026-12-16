"""``doberman catchup`` と、それを初回だけ使う ``onboard``（Issue #274・#287）。"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import catchup, digest
from doggies.commands.session_lock import acquire_patrol_lock
from doggies.domain.common.ports import TurnResult
from doggies.services.confinement import IN_CONTAINER_ENV
from doggies.services.runlog import current_runlog
from tests.commands.conftest import read_runlog_events

MINUTES = Path("1_Communication/Minutes")
KICKOFF = MINUTES / "20260401_1000_kickoff.md"
SCOPE = MINUTES / "20260601_scope.md"
CHARTER = Path("0_KeyContext/charter.md")
QUOTE = "対象は関東の店舗に絞ると決定した"
CURRENT = "- 対象は全国の店舗"
PROPOSAL = {
    "field": "scope",
    "current": {"source": 1, "start_line": 2, "end_line": 2},  # charter.md
    "text": "- 対象は関東の店舗",
    "evidence": [{"source": 3, "start_line": 1, "end_line": 1}],
}
MISCITED = PROPOSAL | {"evidence": [{"source": 2, "start_line": 1, "end_line": 2}]}  # 2 行目は無い
QUESTION = {
    "kind": "missing_information",
    "field": "period",
    "current": None,
    "text": "終了の時期はいつですか。",
    "evidence": [],
}
NO_CHANGE: dict = {"proposals": [], "questions": []}
needs_permissions = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="権限で読めなくできない"
)


class _Backend:
    """応答を返す前に ``during`` を実行する。``reply`` がリストなら呼び出しごとに 1 つ使い、例外なら投げる。

    実際の backend と同じく、応答の本文をイベントに残す。
    """

    def __init__(self, reply: object, during: Callable[[], object] | None, error: Exception | None) -> None:
        self.reply, self.during, self.error = reply, during, error
        self.prompts: list[str] = []

    async def __aenter__(self) -> _Backend:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        if self.during:
            self.during()
        if self.error:
            raise self.error
        reply = self.reply[len(self.prompts) - 1] if isinstance(self.reply, list) else self.reply
        if isinstance(reply, Exception):
            raise reply
        log = current_runlog()
        assert log is not None
        log.event_sync("assistant_text", stage="catchup", text=QUOTE)
        log.event_sync("tool_use", stage="catchup", tool="StructuredOutput", input=reply, input_hint=QUOTE)
        return TurnResult(text="", session_id="catchup", structured_output=reply)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    _write(tmp_path, KICKOFF, "対象は全国の店舗とする。\n")
    _write(tmp_path, SCOPE, f"{QUOTE}。\n")
    _write(tmp_path, CHARTER, f"# 範囲\n{CURRENT}\n")
    return tmp_path


@pytest.fixture
def run(project: Path, monkeypatch):
    """``doberman catchup``（``command`` で ``onboard``）を confined の子として実行し、結果と backend を返す。"""

    def _run(reply: object = NO_CHANGE, *, during=None, error: Exception | None = None, command="catchup"):
        backend = _Backend(reply, during, error)
        monkeypatch.setenv(IN_CONTAINER_ENV, "1")
        monkeypatch.setattr(catchup, "resolve", lambda spec, *, ctx, backend_name: backend)
        return CliRunner().invoke(cli, ["doberman", command, str(project), "--backend", "claude"]), backend

    return _run


ONBOARD = Path(".doggies/doberman/onboard.json")


def test_onboard_shows_once_and_does_not_affect_manual_catchup(project, run):
    _write(project, Path(".doggies/doberman/context-proposals.json"), '{"pending": "keep"}')
    # OS によりロックが案件内に残る。初回取得後を基準に、既存ファイルも含めて比較する。
    with acquire_patrol_lock(project):
        pass
    before = _files(project)
    result, backend = run({"proposals": [PROPOSAL], "questions": []}, command="onboard")
    assert result.exit_code == 0, (result.output, result.exception)
    assert len(backend.prompts) == 1 and "修正案" in result.stdout
    after = _files(project)
    record = after.pop(ONBOARD.as_posix())
    assert record is not None
    assert json.loads(record) == {"format": 1, "initial_review": "shown"}
    assert after == before
    again, backend = run(command="onboard")
    assert again.exit_code == 0 and "表示済み" in again.stdout and not backend.prompts
    manual, backend = run()
    assert manual.exit_code == 0 and len(backend.prompts) == 1


def test_onboard_waits_for_minutes_and_retries_after_failure(project, run):
    for path in (KICKOFF, SCOPE, CHARTER):
        (project / path).unlink()
    result, backend = run(command="onboard")
    assert result.exit_code == 0 and not backend.prompts and "資料なし" in result.stdout
    assert not (project / ONBOARD).exists()
    _write(project, KICKOFF, "初回")
    failed, _ = run({}, command="onboard")
    assert failed.exit_code == 1 and not (project / ONBOARD).exists()
    retry, backend = run(command="onboard")
    assert retry.exit_code == 0 and backend.prompts and (project / ONBOARD).exists()
    assert not (project / CHARTER).exists()


@pytest.mark.parametrize("partial", [True, False])
def test_onboard_keeps_incomplete_input_retryable(project, run, partial):
    if partial:
        (project / SCOPE).write_bytes(b"\xff")
    result, backend = run(command="onboard", during=None if partial else lambda: _write(project, SCOPE, "更新"))
    assert result.exit_code == 1 and backend.prompts and "再試行" in result.stdout
    assert not (project / ONBOARD).exists()


def test_onboard_log_tells_why_it_is_incomplete_without_quotes(project, run):
    """未完了の理由が doctor で読め、RunLog に原文や引用が無い。"""
    (project / KICKOFF).write_bytes(b"\xff")
    _write(project, Path("0_KeyContext/stakeholders.md"), "")
    (project / "0_KeyContext/stakeholders.md").write_bytes(b"\xff")
    proposal = PROPOSAL | {"evidence": [{"source": 2, "start_line": 1, "end_line": 1}]}
    result, _ = run({"proposals": [proposal], "questions": []}, command="onboard",
                    during=lambda: _write(project, CHARTER, "別"))  # fmt: skip
    assert result.exit_code == 1 and "修正案" in result.stdout
    (folder,) = (project / ".doggies/logs/doberman").glob("*-onboard*")
    recorded = json.dumps(read_runlog_events(folder), ensure_ascii=False)
    assert "omitted" in recorded and QUOTE not in recorded and PROPOSAL["text"] not in recorded
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    (report,) = json.loads(response.output)["runs"]
    finished = report["events"][-1]
    assert (finished["event"], finished["outcome"]) == ("onboard_finished", "incomplete")
    assert finished["gaps"] == ["unread_minutes", "unverified_context", "input_changed"]
    assert report["failures"] == ["incomplete"]


@pytest.mark.parametrize("bad", ["{", '{"format":true,"initial_review":"shown"}', '{"format":2}'])
def test_onboard_refuses_bad_record(project, run, bad):
    _write(project, ONBOARD, bad)
    result, backend = run(command="onboard")
    assert result.exit_code == 1 and "read_failed" in result.output and not backend.prompts
    assert (project / ONBOARD).read_bytes() == bad.encode()
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    (report,) = json.loads(response.output)["runs"]
    assert report["events"][-1]["outcome"] == "read_failed"


def test_onboard_retries_if_record_cannot_be_saved(project, run, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr("doggies.commands.doberman.records.publish_document", denied)
        result, backend = run(command="onboard")
    assert result.exit_code == 1 and backend.prompts and "write_failed" in result.output
    assert not (project / ONBOARD).exists()
    retry, backend = run(command="onboard")
    assert retry.exit_code == 0 and backend.prompts


def test_onboard_during_patrol_does_not_start_or_mark_shown(project, run):
    with acquire_patrol_lock(project):
        result, backend = run(command="onboard")
    assert result.exit_code == 1 and not backend.prompts and not (project / ONBOARD).exists()
    assert "ロック" in result.output
    retry, backend = run(command="onboard")
    assert retry.exit_code == 0 and len(backend.prompts) == 1


OWNER = MINUTES / "20260501_owner.md"  # 最初と最後の 30 日のどちらにも入らない
ANSWER = "佐藤さんは営業企画部に所属する"
ASK = QUESTION | {"field": "stakeholders", "text": "佐藤さんの所属はどこですか。", "search_terms": ["佐藤"]}
ASKED: dict = {"proposals": [], "questions": [ASK]}
ANSWERED = {
    "proposals": [
        PROPOSAL
        | {"field": "stakeholders", "current": None, "text": "- 佐藤さん（営業企画部）",
           "evidence": [{"source": 3, "start_line": 1, "end_line": 1}]}
    ],
    "questions": [],
}  # fmt: skip


def _onboard_report(project: Path) -> dict:
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    (report,) = json.loads(response.output)["runs"]
    return {entry["event"]: entry for entry in report["events"]} | {"failures": report["failures"]}


def test_onboard_reads_unread_minutes_once_for_its_questions(project, run):
    """Issue #289 AC-2: 期間外の議事録から答えを探し、時系列に加えて一度だけ生成し直す。"""
    _write(project, OWNER, f"{ANSWER}。\n")
    result, backend = run([ASKED, ANSWERED], command="onboard")
    assert result.exit_code == 0, (result.output, result.exception)
    first, second = backend.prompts
    assert "search_terms" in first and ANSWER not in first
    assert "search_terms" not in second
    assert second.index("全国の店舗とする") < second.index(ANSWER) < second.index(QUOTE)
    assert f"根拠 2026-05-01 {OWNER.as_posix()}:\n    {ANSWER}。\n" in result.stdout
    assert "要確認 0 件" in result.stdout and (project / ONBOARD).exists()
    found = _onboard_report(project)["catchup_followup"]
    assert (found["outcome"], found["candidates"], found["questions"], found["count"]) == ("added", 1, 1, 1)
    assert found["paths"] == [OWNER.as_posix()]


@pytest.mark.parametrize(
    ("unread", "reply", "outcome"),
    [
        (None, {"proposals": [], "questions": [QUESTION]}, "no_candidates"),
        (ANSWER, NO_CHANGE, "no_questions"),
        ("別の話題", ASKED, "no_match"),
        (ANSWER, {"proposals": [], "questions": [ASK | {"search_terms": ["佐", " "]}]}, "no_terms"),
    ],
)
def test_onboard_does_not_generate_again_without_a_lead(project, run, unread, reply, outcome):
    """Issue #289 AC-1"""
    if unread:
        _write(project, OWNER, unread)
    result, backend = run(reply, command="onboard")
    assert result.exit_code == 0 and len(backend.prompts) == 1, result.output
    assert (project / ONBOARD).exists()
    assert _onboard_report(project)["catchup_followup"]["outcome"] == outcome


def test_manual_catchup_does_not_search_unread_minutes(project, run):
    """Issue #289 AC-1"""
    _write(project, OWNER, ANSWER)
    result, backend = run({"proposals": [], "questions": [QUESTION]})
    assert result.exit_code == 0 and len(backend.prompts) == 1
    assert "search_terms" not in backend.prompts[0] and "追加調査" not in result.output
    assert _payloads(project, "catchup_followup") == []


@pytest.mark.parametrize("failure", [RuntimeError("down"), {"proposals": [MISCITED], "questions": []}])
def test_onboard_shows_the_first_result_when_the_second_generation_fails(project, run, failure):
    """Issue #289 AC-3"""
    _write(project, OWNER, ANSWER)
    result, _ = run([ASKED, failure], command="onboard")
    assert result.exit_code == 1 and not (project / ONBOARD).exists()
    warning, shown = result.stdout.split("結果: 要確認")
    assert "追加調査は未完了" in warning and ASK["text"] in shown
    report = _onboard_report(project)
    assert report["onboard_finished"]["gaps"] == ["followup_failed"]
    reason = "call_failed" if isinstance(failure, Exception) else "line_out_of_range"
    assert report["catchup_followup_failed"]["reason"] == reason
    retry, _ = run([ASKED, ANSWERED], command="onboard")
    assert retry.exit_code == 0 and (project / ONBOARD).exists()


def test_onboard_is_incomplete_when_unread_minutes_cannot_be_searched(project, run):
    """Issue #289 AC-3"""
    (project / OWNER).write_bytes(b"\xff")
    result, backend = run(ASKED, command="onboard")
    assert result.exit_code == 1 and len(backend.prompts) == 1 and not (project / ONBOARD).exists()
    assert f"未検討（読めない議事録）: {OWNER.as_posix()}" in result.stdout
    report = _onboard_report(project)
    assert report["onboard_finished"]["gaps"] == ["unread_minutes"]
    assert report["catchup_followup_skipped"]["reason"] == "unreadable"


def test_onboard_rechecks_added_minutes_and_logs_no_content(project, run):
    """Issue #289 AC-3"""
    _write(project, OWNER, ANSWER)
    edits = iter([lambda: None, lambda: _write(project, OWNER, "別の本文")])
    result, _ = run([ASKED, ANSWERED], command="onboard", during=lambda: next(edits)())
    assert result.exit_code == 1 and not (project / ONBOARD).exists()
    assert f"{OWNER.as_posix()}（変更あり" in result.stdout and ANSWER in result.stdout
    (folder,) = (project / ".doggies/logs/doberman").glob("*-onboard*")
    recorded = "".join(path.read_text(encoding="utf-8") for path in folder.rglob("*") if path.is_file())
    assert OWNER.name in recorded and "佐藤" not in recorded and "営業企画部" not in recorded


def _write(project: Path, relative: Path, text: str) -> None:
    (project / relative).parent.mkdir(parents=True, exist_ok=True)
    (project / relative).write_text(text, encoding="utf-8")


def _files(project: Path) -> dict[str, bytes | None]:
    """RunLog 以外のすべてのファイルの中身とフォルダの有無。"""
    logs = project / ".doggies/logs"
    return {
        path.relative_to(project).as_posix(): path.read_bytes() if path.is_file() else None
        for path in project.rglob("*")
        if not path.is_relative_to(logs) and path not in logs.parents
    }


def _events(project: Path) -> list[dict]:
    (run,) = (project / ".doggies/logs/doberman").glob("*-catchup*")
    return read_runlog_events(run)


def _payloads(project: Path, event: str) -> list[dict]:
    return [record["payload"] for record in _events(project) if record["event"] == event]


def test_result_is_shown_with_its_grounds(project, run):
    result, _ = run({"proposals": [PROPOSAL], "questions": [QUESTION]})
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "検討する議事録: 2 件（2026-04-01 10:00 〜 2026-06-01）" in out
    assert "結果: 提案あり（提案 1 件、要確認 1 件）" in out
    assert f"今の記述:\n    {CURRENT}\n" in out
    assert f"根拠 2026-06-01 {SCOPE.as_posix()}:\n    {QUOTE}。\n" in out
    assert "要確認 1［期間］情報不足" in out
    assert "警告" not in result.output


@pytest.mark.parametrize("context", ["missing", "empty", "edited_and_waiting"])
def test_nothing_but_the_run_log_is_written(project, run, context):
    """AC-1: 基本文脈が未作成・空でも、手修正と回答待ちの提案があっても、案件は変わらない。"""
    proposal = PROPOSAL
    if context == "edited_and_waiting":
        _write(project, CHARTER, f"# 範囲（手修正）\n{CURRENT}\n")
        _write(project, Path(".doggies/doberman/context-proposals.json"), '{"pending": {"chat_key": "x"}}')
        _write(project, Path(".doggies/memory/note.md"), "共有メモリ")
    else:
        proposal = PROPOSAL | {"current": None}
        (project / CHARTER).unlink()
        if context == "empty":
            _write(project, CHARTER, "")
        else:
            proposal = proposal | {"evidence": [{"source": 2, "start_line": 1, "end_line": 1}]}
    before = _files(project)
    result, _ = run({"proposals": [proposal], "questions": []})
    assert result.exit_code == 0, result.output
    assert ("修正案" if proposal["current"] else "作成案") in result.stdout
    assert _files(project) == before


@pytest.mark.parametrize(
    ("reply", "text", "outcome"),
    [
        ({"proposals": [PROPOSAL], "questions": []}, "結果: 提案あり", "proposed"),
        ({"proposals": [], "questions": [QUESTION]}, "結果: 要確認", "needs_review"),
        (NO_CHANGE, "結果: 変更不要", "no_change"),
    ],
)
def test_outcomes_are_told_apart(project, run, reply, text, outcome):
    """AC-2"""
    result, _ = run(reply)
    assert result.exit_code == 0 and text in result.stdout
    assert _payloads(project, "catchup_finished")[0]["outcome"] == outcome


def test_no_minutes_ends_without_calling_the_llm(project, run):
    """AC-2: 日付の無い議事録だけなら資料なし。検討しなかったことも示す。"""
    (project / KICKOFF).unlink()
    (project / SCOPE).rename(project / MINUTES / "memo.md")
    result, backend = run()
    assert result.exit_code == 0 and "資料なし" in result.stdout and "名前に日付なし 1 件" in result.stdout
    assert backend.prompts == []


def test_all_unreadable_ends_without_calling_the_llm(project, run):
    """AC-2"""
    for path in (KICKOFF, SCOPE):
        (project / path).write_bytes(b"\xff\xfe")
    result, backend = run()
    assert result.exit_code == 1 and "読取失敗" in result.stderr and "資料なし" not in result.output
    assert result.stdout.count("未検討") == 2
    assert backend.prompts == []


@pytest.mark.parametrize(
    ("reply", "error", "reason"),
    [
        ({"proposals": [MISCITED], "questions": []}, None, "line_out_of_range"),
        (NO_CHANGE, RuntimeError("down"), "call_failed"),
    ],
)
def test_generation_failure_shows_the_reason_and_no_proposal(project, run, reply, error, reason):
    """AC-2"""
    result, _ = run(reply, error=error)
    assert result.exit_code == 1 and "生成失敗" in result.stderr and reason in result.stderr
    assert "結果:" not in result.output
    finished = _payloads(project, "catchup_finished")[0]
    assert (finished["outcome"], finished["reason"]) == ("generation_failed", reason)


def test_too_large_input_is_a_generation_failure(project, run, monkeypatch):
    """AC-2"""
    monkeypatch.setattr(digest, "INPUT_LIMIT_BYTES", 10)
    result, backend = run()
    assert result.exit_code == 1 and "input_too_large" in result.stderr
    assert backend.prompts == []


@needs_permissions
def test_unreadable_parts_are_shown_before_the_result(project, run):
    """AC-2: 読めた議事録だけで続け、読めない議事録・フォルダは未検討、基本文脈は未照合と示す。"""
    (project / KICKOFF).write_bytes(b"\xff\xfe")
    _write(project, Path("0_KeyContext/stakeholders.md"), "関係者")
    _write(project, MINUTES / "2026/20260501_x.md", "x")
    locked = [project / MINUTES / "2026", project / "0_KeyContext/stakeholders.md"]
    for path in locked:
        path.chmod(0)
    try:
        result, backend = run()
    finally:
        for path in locked:
            path.chmod(0o700)
    assert result.exit_code == 0, result.output
    warnings = result.stdout.split("結果:")[0]
    assert f"未検討（読めない議事録）: {KICKOFF.as_posix()}" in warnings
    assert f"未検討（中を一覧できないフォルダ）: {(MINUTES / '2026').as_posix()}" in warnings
    assert "未照合（読めない基本文脈）: 0_KeyContext/stakeholders.md" in warnings
    assert "読み込んだ後に" not in warnings
    assert len(backend.prompts) == 1


@needs_permissions
@pytest.mark.parametrize("mode", [0o000, 0o400])
def test_unreadable_context_folder_is_not_taken_as_missing(project, run, mode):
    """AC-2: 一覧できないフォルダを、基本文脈が未作成の案件と同じに扱わない。"""
    folder = project / "0_KeyContext"
    folder.chmod(mode)
    try:
        result, _ = run()
    finally:
        folder.chmod(0o700)
    assert result.exit_code == 0 and "未照合（読めない基本文脈）: 0_KeyContext。" in result.stdout
    assert "読み込んだ後に" not in result.stdout


@pytest.mark.parametrize(
    ("change", "path", "text"),
    [
        (lambda p: _write(p, SCOPE, "別の本文"), SCOPE, "変更あり"),
        (lambda p: (p / SCOPE).unlink(), SCOPE, "再読できない"),
        (lambda p: _write(p, CHARTER, "別の範囲"), CHARTER, "変更あり"),
        (lambda p: (p / CHARTER).unlink(), CHARTER, "変更あり"),
        (lambda p: (p / CHARTER).write_bytes(b"\xff"), CHARTER, "再読できない"),
        (lambda p: _write(p, Path("0_KeyContext/stakeholders.md"), "新規"), "0_KeyContext/stakeholders.md", "変更あり"),
    ],
)
def test_input_changed_during_generation_is_warned_before_the_result(project, run, change, path, text):
    """AC-3: 作り直さず、対象と警告を結果の前に示す。"""
    result, backend = run({"proposals": [PROPOSAL], "questions": []}, during=lambda: change(project))
    assert result.exit_code == 0, result.output
    warning, shown = result.stdout.split("結果: 提案あり")
    assert f"{Path(path).as_posix()}（{text}" in warning and "読み込み時点" in warning
    assert QUOTE in shown
    assert len(backend.prompts) == 1


def test_tag_only_change_is_not_warned(project, run):
    """AC-3: 議事録の管理タグだけの変更では警告しない。"""
    body = (project / SCOPE).read_text(encoding="utf-8")
    tagged = f"---\nid: 01JABCDEFGHJKMNPQRSTVWXYZ0\ntopics: [範囲]\n---\n{body}"
    result, _ = run(during=lambda: _write(project, SCOPE, tagged))
    assert result.exit_code == 0 and "警告" not in result.stdout


def test_log_tells_the_run_without_quotes(project, run):
    """AC-4: 件数・選定と除外の理由・警告・終了理由が doctor で読め、イベントに原文や引用が無い。"""
    for day in range(1, 13):
        _write(project, MINUTES / f"202604{day + 1:02}_m.md", "定例")
    _write(project, MINUTES / "20260501_late.md", "定例")
    run({"proposals": [PROPOSAL | {"evidence": [{"source": 12, "start_line": 1, "end_line": 1}]}], "questions": []},
        during=lambda: _write(project, CHARTER, "別"))  # fmt: skip
    recorded = json.dumps(_events(project), ensure_ascii=False)
    assert QUOTE not in recorded and CURRENT not in recorded and PROPOSAL["text"] not in recorded
    assert _payloads(project, "tool_use") == [{"tool": "StructuredOutput", "omitted": ["input", "input_hint"]}]

    response = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    (report,) = json.loads(response.output)["runs"]
    events = {(entry["event"], entry.get("reason")): entry for entry in report["events"]}
    assert report["run_kind"] == "catchup" and report["failures"] == []
    assert events["catchup_selected", None]["count"] == len(events["catchup_selected", None]["paths"]) == 11
    assert events["catchup_not_selected", "over_limit"]["count"] == 3
    assert events["catchup_not_selected", "out_of_range"]["paths"] == [(MINUTES / "20260501_late.md").as_posix()]
    assert events["catchup_input_changed", "changed"]["path"] == CHARTER.as_posix()
    assert events["catchup_finished", None]["outcome"] == "proposed"


def test_doctor_names_the_failure_and_its_place(project, run):
    """AC-4"""
    run({"proposals": [PROPOSAL, MISCITED], "questions": []})
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    (report,) = json.loads(response.output)["runs"]
    finished = report["events"][-1]
    assert report["failures"] == ["generation_failed"]
    assert (finished["reason"], finished["place"]) == ("line_out_of_range", "proposals[1].evidence[0]")
    assert [finished[key] for key in ("source", "start_line", "end_line", "line_count")] == [2, 1, 2, 1]
    assert finished["path"] == KICKOFF.as_posix()
    assert QUOTE not in json.dumps(_events(project), ensure_ascii=False)
