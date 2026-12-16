"""``doberman catchup`` と、それで基本文脈を作る ``onboard``（Issue #274・#287・#292）。"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import catchup, context_files, context_proposals, digest, onboard, records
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


def _certain(reply: object) -> object:
    if not isinstance(reply, dict) or "proposals" not in reply:
        return reply
    return reply | {"proposals": [{"certainty": "confirmed"} | item for item in reply["proposals"]]}


@pytest.fixture
def run(project: Path, monkeypatch):
    """``doberman catchup``（``command`` で ``onboard``）を confined の子として実行し、結果と backend を返す。"""

    def _run(reply: object = NO_CHANGE, *, during=None, error: Exception | None = None, command="catchup"):
        if command == "onboard":  # 確かさを問わないテストの提案は、確定とみなす
            replies = [_certain(one) for one in (reply if isinstance(reply, list) else [reply])]
            reply = replies if isinstance(reply, list) else replies[0]
        backend = _Backend(reply, during, error)
        monkeypatch.setenv(IN_CONTAINER_ENV, "1")
        monkeypatch.setattr(catchup, "resolve", lambda spec, *, ctx, backend_name: backend)
        return CliRunner().invoke(cli, ["doberman", command, str(project), "--backend", "claude"]), backend

    return _run


STAKEHOLDERS = Path("0_KeyContext/stakeholders.md")
PURPOSE = {
    "field": "purpose",
    "current": None,
    "text": "店舗の在庫を減らす",
    "evidence": [{"source": 1, "start_line": 1, "end_line": 1}],
    "certainty": "confirmed",
}
PERSON = PURPOSE | {"field": "stakeholders", "text": "- 田中さん（責任者）"}
CONFLICT = QUESTION | {
    "kind": "conflict",
    "field": "scope",
    "evidence": [{"source": number, "start_line": 1, "end_line": 1} for number in (1, 2)],
}


def _reply(*proposals: dict, questions: tuple = ()) -> dict:
    return {"proposals": list(proposals), "questions": list(questions)}


@pytest.fixture
def bare(project):
    """基本文脈がまだ無い案件。"""
    (project / CHARTER).unlink()
    return project


@pytest.fixture
def answers(monkeypatch):
    """端末で答える利用者。``None`` は中断。聞かれた回数を返す。"""

    def _answers(*values: bool | None, during: Callable[[], object] | None = None) -> list[str]:
        asked: list[str] = []
        left = iter(values)

        def confirm(text: str, default: bool) -> bool:
            assert default is False
            asked.append(text)
            if during:
                during()
            value = next(left)
            if value is None:
                raise click.Abort
            return value

        monkeypatch.setattr(onboard, "_interactive", lambda: True)
        monkeypatch.setattr(onboard.click, "confirm", confirm)
        return asked

    return _answers


@pytest.mark.parametrize("charter", [None, "", "手で書いた目的"])
@pytest.mark.parametrize("stakeholders", [None, "", "手で書いた関係者"])
def test_onboard_creates_only_the_missing_files(bare, run, charter, stakeholders):
    """Issue #292 AC-1: 既存分は 0 バイトでも変えない。両方あれば調査しない。"""
    given = {CHARTER: charter, STAKEHOLDERS: stakeholders}
    for path, text in given.items():
        if text is not None:
            _write(bare, path, text)
    shift = sum(text is not None for text in given.values())  # 資料の番号は基本文脈が先
    evidence = [{"source": 1 + shift, "start_line": 1, "end_line": 1}]
    reply = _reply(PURPOSE | {"evidence": evidence}, PERSON | {"evidence": evidence})
    result, backend = run(reply, command="onboard")
    assert result.exit_code == 0, (result.output, result.exception)
    assert len(backend.prompts) == (0 if shift == 2 else 1)
    made = {
        CHARTER: "# 案件の概要\n\n## 目的\n\n- 店舗の在庫を減らす\n",
        STAKEHOLDERS: "# 主要関係者\n\n- 田中さん（責任者）\n",
    }
    for path, text in given.items():
        assert (bare / path).read_text(encoding="utf-8") == (made[path] if text is None else text)
    assert _onboard_report(bare)["onboard_finished"]["outcome"] == ("already_exists" if shift == 2 else "created")


def test_onboard_writes_only_confirmed_facts(bare, run):
    """Issue #292 AC-2: 推定・未決・食い違いに頼る提案は、端末でなければ書かずに保留と示す。"""
    kickoff, scope = ([{"source": number, "start_line": 1, "end_line": 1}] for number in (1, 2))
    _write(bare, KICKOFF, "対象は全国の店舗とする。\n目的は在庫の削減。\n")
    reply = _reply(
        PURPOSE | {"evidence": [{"source": 1, "start_line": 2, "end_line": 2}]},
        PURPOSE | {"field": "background", "text": "推定の背景", "evidence": kickoff, "certainty": "inferred"},
        PURPOSE | {"field": "period", "text": "未決の期間", "evidence": scope, "certainty": "undecided"},
        PURPOSE | {"field": "scope", "text": "対象は関東", "evidence": scope},
        questions=(CONFLICT,),
    )
    result, _ = run(reply, command="onboard")
    assert result.exit_code == 0, result.output
    assert (bare / CHARTER).read_text(encoding="utf-8") == "# 案件の概要\n\n## 目的\n\n- 店舗の在庫を減らす\n"
    for number, reason in ((2, "推定"), (3, "決まっていない"), (4, "食い違い")):
        assert any(f"保留: 提案 {number}" in line and reason in line for line in result.stdout.splitlines())
    report = _onboard_report(bare)
    assert report["onboard_approval"]["outcome"] == "not_terminal"
    assert report["onboard_finished"]["outcome"] == "partially_created"


GUESS = PURPOSE | {"field": "background", "text": "推定の背景", "certainty": "inferred"}
PLAN = PURPOSE | {"field": "period", "text": "未決の期間", "certainty": "undecided"}


def test_onboard_adds_only_the_approved_proposals(bare, run, answers):
    """Issue #292 AC-2: 承認した提案だけを足す。作れなかったファイルの提案は聞かない。"""
    asked = answers(True, False)
    result, _ = run(_reply(PURPOSE, GUESS, PLAN, PERSON | {"certainty": "inferred"}), command="onboard")
    assert result.exit_code == 0, result.output
    assert len(asked) == 2 and not (bare / STAKEHOLDERS).exists()
    text = (bare / CHARTER).read_text(encoding="utf-8")
    assert text == "# 案件の概要\n\n## 背景\n\n- 推定の背景\n\n## 目的\n\n- 店舗の在庫を減らす\n"
    found = _onboard_report(bare)["onboard_approval"]
    assert (found["outcome"], found["held"], found["approved"]) == ("answered", 2, 1)


@pytest.mark.parametrize(
    ("values", "edit", "outcome", "code"),
    [
        ((False, False), None, "answered", 0),
        ((True, None), None, "interrupted", 0),
        ((True, True), SCOPE, "input_changed", 1),
        ((True, True), CHARTER, "write_failed", 1),
    ],
)
def test_onboard_reflects_nothing_without_a_valid_approval(bare, run, answers, values, edit, outcome, code):
    """Issue #292 AC-2・AC-5: 却下・中断・聞いている間の変更では足さず、手修正を残す。"""
    answers(*values, during=(lambda: _write(bare, edit, "手修正")) if edit else None)
    result, _ = run(_reply(PURPOSE, GUESS, PLAN), command="onboard")
    assert result.exit_code == code, result.output
    text = (bare / CHARTER).read_text(encoding="utf-8")
    assert text == ("手修正" if edit == CHARTER else "# 案件の概要\n\n## 目的\n\n- 店舗の在庫を減らす\n")
    report = _onboard_report(bare)
    assert report["onboard_approval"]["outcome"] == outcome
    assert ("approval_failed" in report["failures"]) == bool(code)


def test_onboard_waits_for_confirmed_facts(bare, run):
    """Issue #292 AC-4: 資料も確証も無ければ作らず、揃うまで不足分を調べ直す。"""
    minutes = [(path, (bare / path).read_text(encoding="utf-8")) for path in (KICKOFF, SCOPE)]
    for path, _ in minutes:
        (bare / path).unlink()
    result, backend = run(command="onboard")
    assert result.exit_code == 0 and not backend.prompts and "資料なし" in result.stdout
    for path, text in minutes:
        _write(bare, path, text)
    for reply in (NO_CHANGE, _reply(GUESS), _reply(questions=(QUESTION,))):
        result, backend = run(reply, command="onboard")
        assert result.exit_code == 0 and len(backend.prompts) == 1, result.output
        assert not list((bare / "0_KeyContext").iterdir()) and "確証のある情報がありません" in result.stdout
    run(_reply(PURPOSE), command="onboard")
    before = (bare / CHARTER).read_bytes()
    second = [{"source": 2, "start_line": 1, "end_line": 1}]
    run(_reply(PERSON | {"evidence": second}), command="onboard")
    assert (bare / STAKEHOLDERS).exists() and (bare / CHARTER).read_bytes() == before
    result, backend = run(command="onboard")
    assert result.exit_code == 0 and not backend.prompts and "作成済み" in result.stdout


def test_manual_catchup_neither_asks_for_certainty_nor_creates(bare, run):
    """Issue #292 AC-3"""
    before = _files(bare)
    plain = {key: value for key, value in PURPOSE.items() if key != "certainty"}
    result, backend = run(_reply(plain))
    assert result.exit_code == 0 and "certainty" not in backend.prompts[0]
    assert _files(bare) == before


def test_onboard_creates_the_whole_text_over_the_limit_and_patrol_proposes_a_tidy(bare, run):
    """Issue #292 AC-3: 上限内を指示し、超えても切らない。次の巡回の判定が整理の会話を割り当てる。"""
    _write(bare, Path("0_KeyContext/stakeholder_list.md"), "別" * 100)
    long = "長" * (context_files.SIZE_LIMIT + 1)
    result, backend = run(_reply(PURPOSE | {"text": long}), command="onboard")
    assert result.exit_code == 0, result.output
    assert "既存の 100 字を含めて合計 5,000 字以内" in backend.prompts[0]
    assert long in (bare / CHARTER).read_text(encoding="utf-8")
    assert context_proposals.start(bare)["tidy_start"]["text"] == context_proposals.TIDY_PROMPT


@pytest.mark.parametrize("partial", [True, False])
def test_onboard_creates_nothing_from_incomplete_input(bare, run, partial):
    """Issue #292 AC-3・AC-5"""
    if partial:
        (bare / SCOPE).write_bytes(b"\xff")
    during = None if partial else lambda: _write(bare, SCOPE, "更新")
    result, backend = run(_reply(PURPOSE), command="onboard", during=during)
    assert result.exit_code == 1 and backend.prompts and "再試行" in result.stdout
    assert not (bare / CHARTER).exists()


def test_onboard_keeps_a_file_made_by_hand_during_the_review(bare, run):
    """Issue #292 AC-5"""
    result, _ = run(_reply(PURPOSE), command="onboard", during=lambda: _write(bare, CHARTER, "手作業"))
    assert result.exit_code == 1 and (bare / CHARTER).read_text(encoding="utf-8") == "手作業"
    assert f"{CHARTER.as_posix()}（変更あり" in result.stdout
    assert _onboard_report(bare)["onboard_finished"]["gaps"] == ["input_changed"]


def test_onboard_keeps_a_file_made_by_hand_just_before_writing(bare, run, monkeypatch):
    """Issue #292 AC-5: 無いと確かめた後、書く直前に作られたファイルも置き換えない。"""
    real = context_files.create_file

    def late(directory, dir_fd, name, data):
        _write(bare, CHARTER, "手作業")
        real(directory, dir_fd, name, data)

    monkeypatch.setattr(context_files, "create_file", late)
    result, _ = run(_reply(PURPOSE), command="onboard")
    assert result.exit_code == 1 and "conflict" in result.stdout
    assert (bare / CHARTER).read_text(encoding="utf-8") == "手作業"
    (folder,) = (bare / ".doggies/logs/doberman").glob("*-onboard*")
    files = [record["payload"] for record in read_runlog_events(folder) if record["event"] == "onboard_file"]
    assert [(entry["outcome"], entry["reason"]) for entry in files] == [("failed", "conflict"), ("no_confirmed", None)]


def test_onboard_does_not_take_an_unreadable_file_as_missing(project, run):
    """Issue #292 AC-5"""
    (project / CHARTER).write_bytes(b"\xff")
    result, backend = run(command="onboard")
    assert result.exit_code == 1 and not backend.prompts
    assert "read_failed" in result.output and CHARTER.as_posix() in result.output
    assert (project / CHARTER).read_bytes() == b"\xff"
    assert _onboard_report(project)["onboard_finished"]["outcome"] == "read_failed"


def test_onboard_ignores_the_old_record_and_other_names(bare, run):
    """Issue #292 AC-6: 以前の表示済みの記録でも別名のファイルでも止まらず、別名は照合に使わない。"""
    _write(bare, Path(".doggies/doberman/onboard.json"), '{"format": 1, "initial_review": "shown"}')
    other = Path("0_KeyContext/stakeholder_list.md")
    _write(bare, other, "別名の本文")
    result, backend = run(_reply(PURPOSE, PERSON), command="onboard")
    assert result.exit_code == 0, result.output
    assert "別名の本文" not in backend.prompts[0] and other.name in result.stdout
    assert (bare / STAKEHOLDERS).exists() and (bare / other).read_text(encoding="utf-8") == "別名の本文"


def test_onboard_retries_only_what_is_still_missing(bare, run, monkeypatch):
    """Issue #292 AC-6: 片方の書き込みに失敗しても成功分を残し、次は不足分だけ作る。消せばまた作る。"""
    real = context_files.create_file

    def denied(directory, dir_fd, name, data):
        if name == STAKEHOLDERS.name:
            raise PermissionError
        real(directory, dir_fd, name, data)

    with monkeypatch.context() as patch:
        patch.setattr(context_files, "create_file", denied)
        result, _ = run(_reply(PURPOSE, PERSON), command="onboard")
    assert result.exit_code == 1 and "PermissionError" in result.stdout
    assert (bare / CHARTER).exists() and not (bare / STAKEHOLDERS).exists()
    report = _onboard_report(bare)
    assert (report["onboard_file"]["outcome"], report["onboard_file"]["reason"]) == ("failed", "PermissionError")
    assert "write_failed" in report["failures"]
    before = (bare / CHARTER).read_bytes()
    second = [{"source": 2, "start_line": 1, "end_line": 1}]
    for _ in range(2):
        result, _ = run(_reply(PERSON | {"evidence": second}), command="onboard")
        assert result.exit_code == 0 and (bare / CHARTER).read_bytes() == before
        (bare / STAKEHOLDERS).unlink()


def test_create_file_leaves_nothing_when_the_write_fails(tmp_path, monkeypatch):
    (tmp_path / "0_KeyContext").mkdir()

    def failing(fd):
        raise OSError("full")

    monkeypatch.setattr(records.os, "fsync", failing)
    written = context_files.operate(tmp_path, command="write", path="charter.md", expected="missing", text="x")
    assert not written["ok"] and list((tmp_path / "0_KeyContext").iterdir()) == []


def test_onboard_log_tells_why_it_is_incomplete_without_quotes(project, run):
    """未完了の理由が doctor で読め、RunLog に原文や引用が無い。"""
    (project / KICKOFF).write_bytes(b"\xff")
    proposal = PROPOSAL | {"evidence": [{"source": 2, "start_line": 1, "end_line": 1}]}
    result, _ = run({"proposals": [proposal], "questions": []}, command="onboard",
                    during=lambda: _write(project, CHARTER, "別"))  # fmt: skip
    assert result.exit_code == 1 and "修正案" in result.stdout
    (folder,) = (project / ".doggies/logs/doberman").glob("*-onboard*")
    recorded = json.dumps(read_runlog_events(folder), ensure_ascii=False)
    assert "omitted" in recorded and QUOTE not in recorded and PROPOSAL["text"] not in recorded
    report = _onboard_report(project)
    assert report["onboard_finished"]["gaps"] == ["unread_minutes", "input_changed"]
    assert report["failures"] == ["incomplete"]


def test_onboard_log_tells_what_was_created_without_content(bare, run, answers):
    """Issue #292 AC-7: 作成・保留・承認の結果が doctor で読め、RunLog に本文と引用が無い。"""
    answers(True)
    result, _ = run(_reply(PURPOSE, GUESS), command="onboard")
    assert result.exit_code == 0, result.output
    (folder,) = (bare / ".doggies/logs/doberman").glob("*-onboard*")
    recorded = "".join(path.read_text(encoding="utf-8") for path in folder.rglob("*") if path.is_file())
    for secret in (PURPOSE["text"], GUESS["text"], "対象は全国の店舗とする"):
        assert secret in result.stdout + (bare / CHARTER).read_text(encoding="utf-8") and secret not in recorded
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(bare), "--json"])
    (run_report,) = json.loads(response.output)["runs"]
    files = {e["path"]: e for e in run_report["events"] if e["event"] == "onboard_file"}
    assert (files[CHARTER.as_posix()]["outcome"], files[CHARTER.as_posix()]["inferred"]) == ("created", 1)
    assert files[STAKEHOLDERS.as_posix()]["outcome"] == "no_confirmed"


def test_onboard_during_patrol_does_not_start_or_mark_shown(project, run):
    with acquire_patrol_lock(project):
        result, backend = run(command="onboard")
    assert result.exit_code == 1 and not backend.prompts and not (project / STAKEHOLDERS).exists()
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
    assert "要確認 0 件" in result.stdout and "営業企画部" in (project / STAKEHOLDERS).read_text(encoding="utf-8")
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
    assert result.exit_code == 1 and not (project / STAKEHOLDERS).exists()
    warning, shown = result.stdout.split("結果: 要確認")
    assert "追加調査は未完了" in warning and ASK["text"] in shown
    report = _onboard_report(project)
    assert report["onboard_finished"]["gaps"] == ["followup_failed"]
    reason = "call_failed" if isinstance(failure, Exception) else "line_out_of_range"
    assert report["catchup_followup_failed"]["reason"] == reason
    retry, _ = run([ASKED, ANSWERED], command="onboard")
    assert retry.exit_code == 0 and (project / STAKEHOLDERS).exists()


def test_onboard_is_incomplete_when_unread_minutes_cannot_be_searched(project, run):
    """Issue #289 AC-3"""
    (project / OWNER).write_bytes(b"\xff")
    result, backend = run(ASKED, command="onboard")
    assert result.exit_code == 1 and len(backend.prompts) == 1 and not (project / STAKEHOLDERS).exists()
    assert f"未検討（読めない議事録）: {OWNER.as_posix()}" in result.stdout
    report = _onboard_report(project)
    assert report["onboard_finished"]["gaps"] == ["unread_minutes"]
    assert report["catchup_followup_skipped"]["reason"] == "unreadable"


def test_onboard_rechecks_added_minutes_and_logs_no_content(project, run):
    """Issue #289 AC-3"""
    _write(project, OWNER, ANSWER)
    edits = iter([lambda: None, lambda: _write(project, OWNER, "別の本文")])
    result, _ = run([ASKED, ANSWERED], command="onboard", during=lambda: next(edits)())
    assert result.exit_code == 1 and not (project / STAKEHOLDERS).exists()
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
