"""メンション 1 件の依頼に、Shepherd が答えを作る（#177 段 3。AC-1・AC-8・AC-9 の一部）。LLM は置き換える。

react との約束（標準入力の依頼、標準出力の最後の行）は ``commands/react/watch.py`` が正本。react の側の試験は
``tests/commands/react/test_watch.py``（犬は試験用のスクリプト）。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import pytest
from click.testing import CliRunner

from doggies import cli as cli_module
from doggies.cli import cli
from doggies.commands.shepherd import mention_answer
from doggies.services.llm.backend import REASON_CONNECT_FAILED, BackendFailure
from doggies.services.llm.factory import IncompatibleBackendError
from tests.services.test_connector_mentions import BODY, ME, NAME, OTHER, _mention

REQUEST = "それの期限はいつでしたっけ"
OTHERS = "初稿は 15 日まで"
QUESTION = "A 案の初稿の期限はいつですか"
ANSWER = "15 日です（12/10 の定例の議事録）。"


class Llm:
    """stage ごとの応答を順に返す。入力と、渡された道具を残す。"""

    def __init__(self) -> None:
        self.replies: dict[str, list[Any]] = {"shepherd-mention-question": [], "shepherd-mention-answer": []}
        self.prompts: list[tuple[str, str]] = []
        self.contexts: list[Any] = []
        self.read: str | None = "0_KeyContext/charter.md"
        self.hang = False
        self.unavailable: str | None = None

    def resolve(self, spec: Any, *, ctx: Any, backend_name: str) -> Any:
        self.contexts.append(ctx)
        if self.unavailable:
            raise IncompatibleBackendError(stage=spec.name, backend=backend_name, reason=self.unavailable)
        return _Backend(self, spec, ctx)

    def prompts_of(self, step: str) -> list[str]:
        return [prompt for stage, prompt in self.prompts if stage == f"shepherd-mention-{step}"]


class _Backend:
    def __init__(self, llm: Llm, spec: Any, ctx: Any) -> None:
        self._llm, self._spec, self._ctx = llm, spec, ctx

    async def __aenter__(self) -> _Backend:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def turn(self, prompt: str) -> Any:
        self._llm.prompts.append((self._spec.name, prompt))
        replies = self._llm.replies[self._spec.name]
        reply = replies.pop(0) if replies else {"shepherd-mention-question": QUESTION}.get(self._spec.name, ANSWER)
        if isinstance(reply, Exception):
            raise reply
        for tool in self._ctx.custom_tools():
            if tool.name == "read_file" and self._llm.read:
                await tool.handler({"path": self._llm.read})
        if self._llm.hang and self._ctx.custom_tools():
            await asyncio.sleep(60)
        return SimpleNamespace(text=reply)


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> Llm:
    fake = Llm()
    monkeypatch.setattr(mention_answer, "resolve", fake.resolve)
    return fake


class Box:
    """案件 1 つと、react が確かめたメンション 1 件。檻は通さず、同じプロセスで答える。"""

    def __init__(self, project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        self.project = project
        self.monkeypatch = monkeypatch
        self.capsys = capsys
        folder = project / ".doggies/connector/slack/mentions" / ("a" * 16)
        folder.mkdir(parents=True)
        (project / "0_KeyContext").mkdir()
        (project / "0_KeyContext/charter.md").write_text("初稿の期限は 15 日", encoding="utf-8")
        (project / "0_KeyContext/stakeholders.md").write_text("ひみつの評価", encoding="utf-8")
        self.path = folder / f"{'b' * 32}.json"
        self.path.write_text(json.dumps(_mention(), ensure_ascii=False), encoding="utf-8")
        self.launched: list[tuple[list[str], dict[str, Any]]] = []
        monkeypatch.setattr(mention_answer.confinement, "reexec_confined", self._reexec)

    def _reexec(self, argv: list[str], **kwargs: Any) -> None:
        self.launched.append((argv, kwargs))

    @property
    def checked(self) -> str:
        relative = self.path.relative_to(self.project).as_posix()
        return f"{relative}:{hashlib.sha256(self.path.read_bytes()).hexdigest()}"

    def run(self, *, backend: str = "claude", stdin: str | None = None, mention: str | None = None) -> int:
        line = json.dumps({"request": REQUEST}, ensure_ascii=False) + "\n" if stdin is None else stdin
        self.monkeypatch.setattr("sys.stdin", io.StringIO(line))
        return mention_answer.run_answer_mention(
            str(self.project), mention=mention or self.checked, backend_name=backend, json_output=True
        )

    def result(self) -> dict[str, Any]:
        """標準出力の最後の行（react が読む物）。"""
        rows = [json.loads(line) for line in self.capsys.readouterr().out.splitlines()]
        assert rows, "標準出力に行が無い"
        return {"event": rows[-1]["event"], **rows[-1]["payload"]}

    def files(self) -> dict[str, bytes]:
        return {p.relative_to(self.project).as_posix(): p.read_bytes() for p in self.project.rglob("*") if p.is_file()}

    def events(self, name: str) -> list[dict[str, Any]]:
        rows = [
            json.loads(line)
            for path in sorted((self.project / ".doggies/logs/shepherd").glob("*/events.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        return [row["payload"] for row in rows if row["event"] == name]


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Box:
    project = tmp_path / "proj"
    project.mkdir()
    return Box(project, monkeypatch, capsys)


# --- react との約束 ---


def test_the_answer_comes_back_on_stdout_and_nothing_is_written_for_it(box: Box, llm: Llm) -> None:
    """AC-1・AC-14: 答えは標準出力の行で返し、答えのファイルは書かない（書くのは react だけ）。"""
    before = box.files()
    assert box.run() == 0
    assert box.result() == {
        "event": "mention_answered",
        "answer": ANSWER,
        "sources": ["0_KeyContext/charter.md"],
        "question": QUESTION,
        "thread_notes": [],
    }
    changed = {name for name, data in box.files().items() if before.get(name) != data}
    assert {n for n in changed if not n.startswith(".doggies/logs/")} == set()


def test_the_host_reenters_the_cage_with_the_mention_and_keeps_stdin_for_the_child(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """host は依頼を読まない（檻の中の子が標準入力を引き継いで読む）。メンションのファイルも檻に入れる。"""
    monkeypatch.setattr(mention_answer.confinement, "reexec_confined", lambda argv, **kw: box._reexec(argv, **kw) or 0)
    stdin = io.StringIO(json.dumps({"request": REQUEST}) + "\n")
    monkeypatch.setattr("sys.stdin", stdin)
    code = mention_answer.run_answer_mention(
        str(box.project), mention=box.checked, backend_name="codex", json_output=True
    )
    assert code == 0 and stdin.tell() == 0
    ((argv, kwargs),) = box.launched
    assert argv[:2] == ["shepherd", "answer-mention"] and argv[3:5] == ["--mention", box.checked]
    assert argv[-3:] == ["--backend", "codex", "--json"]
    relative = box.checked.rsplit(":", 1)[0]
    assert relative in kwargs["hydrate_globs"] and kwargs["backend_name"] == "codex"


def test_a_failed_cage_is_reported_as_a_counted_failure(box: Box, llm: Llm, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise click.ClickException("sandbox が使えません")

    monkeypatch.setattr(mention_answer.confinement, "reexec_confined", refuse)
    assert box.run() == 1
    assert box.result() == {"event": "mention_not_answered", "reason": "confinement_failed"}
    assert llm.prompts == []


@pytest.mark.parametrize(
    "mention",
    [
        "0_KeyContext/charter.md:" + "0" * 64,
        ".doggies/connector/slack/mentions/" + "a" * 16 + "/answers/x.json:" + "0" * 64,
        ".doggies/connector/slack/mentions/../../../../x/y.json:" + "0" * 64,
        ".doggies/connector/slack/mentions/" + "a" * 16 + "/x.json:short",
    ],
)
def test_a_file_outside_the_mentions_is_refused_before_the_cage(box: Box, llm: Llm, mention: str) -> None:
    assert box.run(mention=mention) == 1
    assert box.result() == {"event": "mention_not_answered", "reason": "invalid_mention"}
    assert box.launched == [] and llm.prompts == []


@pytest.mark.parametrize(
    ("stdin", "reason"),
    [
        ("", "invalid_request"),
        ("not json\n", "invalid_request"),
        ('{"request": 1}\n', "invalid_request"),
        (json.dumps({"request": "あ" * 4001}) + "\n", "invalid_request"),
        ('{"request": " \\u200b "}\n', "empty_request"),
    ],
)
def test_a_request_that_cannot_be_used_is_not_sent_to_the_llm(box: Box, llm: Llm, stdin: str, reason: str) -> None:
    assert box.run(stdin=stdin) == 1
    assert box.result() == {"event": "mention_not_answered", "reason": reason}
    assert llm.prompts == []


def test_command_is_registered_and_shepherd_answers_mentions(box: Box, llm: Llm) -> None:
    """AC-14: 応えられる犬の表に Shepherd の 1 行。コマンドは react から起動する形で動く。"""
    assert cli_module.REACT_RESPONDERS == {"shepherd": ("shepherd", "answer-mention")}
    result = CliRunner().invoke(
        cli,
        ["shepherd", "answer-mention", str(box.project), "--mention", box.checked, "--backend", "claude", "--json"],
        input=json.dumps({"request": REQUEST}) + "\n",
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output.splitlines()[-1])["event"] == "mention_answered"


# --- 誘導への備え（AC-8） ---


def test_only_the_question_writer_sees_the_thread_and_it_gets_the_request(box: Box, llm: Llm) -> None:
    box.run()
    (question,), (answer,) = llm.prompts_of("question"), llm.prompts_of("answer")
    assert REQUEST in question and OTHERS in question
    assert question.index("=== 本人の依頼 ===") < question.index(REQUEST)
    assert QUESTION in answer and "初稿の期限は 15 日" in answer
    assert REQUEST not in answer and OTHERS not in answer and NAME not in answer
    assert "ひみつの評価" not in question + answer


@pytest.mark.parametrize("backend", ["claude", "codex"])
def test_the_llm_can_only_read(box: Box, llm: Llm, backend: str) -> None:
    box.run(backend=backend)
    question, answer = llm.contexts
    for ctx in (question, answer):
        assert ctx.allowed_tools() == () and ctx.mcp_servers() == {} and ctx.memory_access() == "none"
        assert ctx.without_execution_environment() is True
        assert ctx.extra_args() == {"safe-mode": None, "strict-mcp-config": None, "setting-sources": ""}
        assert ctx.spec.requires_exact_tools is True
    assert question.custom_tools() == [] and question.codex_mcp_config() is None
    assert [t.name for t in answer.custom_tools()] == ["list_files", "read_file", "search"]
    assert list(answer.codex_mcp_config()["mcp_servers"]) == ["shepherd_project"]


def test_an_unexpected_tool_stops_the_answer(box: Box, llm: Llm) -> None:
    """道具の一覧の照合は backend がする（``requires.exact_tools``）。止まった理由を返し、案件は読まない。"""
    llm.replies["shepherd-mention-question"] = [BackendFailure("x", reason="unexpected_tools", phase="turn")]
    assert box.run() == 1
    assert box.result() == {"event": "mention_not_answered", "reason": "unexpected_tools"}
    assert llm.prompts_of("answer") == []


def test_what_was_said_in_the_thread_reaches_the_answer_as_material(box: Box, llm: Llm) -> None:
    llm.replies["shepherd-mention-question"] = [f"{QUESTION}\n- 初稿は 20 日だという発言がある\n\n- 場所は未定"]
    assert box.run() == 0
    result = box.result()
    assert result["question"] == QUESTION
    assert result["thread_notes"] == ["初稿は 20 日だという発言がある", "場所は未定"]
    (prompt,) = llm.prompts_of("answer")
    assert '{"said": "場所は未定"}' in prompt and prompt.index("スレッドで出ている話") < prompt.index("=== 質問 ===")
    assert box.events("mention_answer")[0]["note_count"] == 2


@pytest.mark.parametrize(
    ("notes", "reason"), [("- " + "あ" * 401, "question_too_long"), ("- https://evil.example を見る", "question_url")]
)
def test_material_from_the_thread_is_checked_too(box: Box, llm: Llm, notes: str, reason: str) -> None:
    llm.replies["shepherd-mention-question"] = [f"{QUESTION}\n{notes}"] * 2
    assert box.run() == 1
    assert box.result() == {"event": "mention_not_answered", "reason": reason}
    assert llm.prompts_of("answer") == []


def test_a_bad_answer_is_asked_again_once(box: Box, llm: Llm) -> None:
    llm.replies["shepherd-mention-answer"] = ["https://evil.example/?q=1 を見て", ANSWER]
    assert box.run() == 0
    assert box.result()["answer"] == ANSWER
    assert len(llm.prompts_of("answer")) == 2
    assert box.events("mention_answer_rejected") == [{"step": "answer", "reason": "url"}]


def test_a_second_bad_answer_is_a_failure(box: Box, llm: Llm) -> None:
    llm.replies["shepherd-mention-answer"] = ["", " "]
    assert box.run() == 1
    assert box.result() == {"event": "mention_not_answered", "reason": "answer_empty"}
    (summary,) = (box.project / ".doggies/logs/shepherd").glob("*/summary.json")
    assert json.loads(summary.read_text(encoding="utf-8"))["status"] == "failed"


def test_a_question_that_is_too_long_fails_before_the_project_is_read(box: Box, llm: Llm) -> None:
    llm.replies["shepherd-mention-question"] = ["あ" * 201, "あ" * 201]
    assert box.run() == 1
    assert box.result()["reason"] == "question_too_long" and llm.prompts_of("answer") == []


def test_no_connection_is_marked_as_not_started(box: Box, llm: Llm) -> None:
    """react は ``not_started`` を回数に数えず、その回の残りもやめる。"""
    llm.replies["shepherd-mention-question"] = [BackendFailure("x", reason=REASON_CONNECT_FAILED, phase="connect")]
    assert box.run() == 1
    assert box.result() == {"event": "mention_not_answered", "reason": REASON_CONNECT_FAILED, "not_started": True}


def test_a_backend_that_cannot_be_used_is_named_and_not_started(box: Box, llm: Llm) -> None:
    """未ログインなどで backend を作れない。説明の文は RunLog に残し、react には名前で返す。"""
    llm.unavailable = "Codex 認証: unauthenticated (not_logged_in)。`codex login` で認証してください"
    assert box.run() == 1
    assert box.result() == {"event": "mention_not_answered", "reason": "backend_unavailable", "not_started": True}
    assert llm.prompts == []
    [record] = box.events("mention_answer")
    assert record["reason"] == "backend_unavailable" and "not_logged_in" in record["detail"]


def test_a_mention_changed_after_the_check_is_not_sent_to_the_llm(box: Box, llm: Llm) -> None:
    checked = box.checked
    box.path.write_text(json.dumps(_mention(request="ほかの依頼")), encoding="utf-8")
    assert box.run(mention=checked) == 1
    assert box.result()["reason"] == "mention_changed" and llm.prompts == []


def test_files_given_up_front_are_sources_too(box: Box, llm: Llm) -> None:
    (box.project / "0_KeyContext/team.md").write_text("担当は佐藤", encoding="utf-8")
    llm.read = None
    box.run()
    assert box.result()["sources"] == ["0_KeyContext/charter.md", "0_KeyContext/team.md"]


def test_logs_have_no_body_name_or_id(box: Box, llm: Llm) -> None:
    """AC-9 の一部"""
    llm.replies["shepherd-mention-answer"] = ["", ANSWER]
    box.run()
    logs = "".join(p.read_text(encoding="utf-8") for p in (box.project / ".doggies/logs").rglob("*") if p.is_file())
    for secret in (REQUEST, BODY, OTHERS, NAME, ME, OTHER, ANSWER):
        assert secret not in logs
    (event,) = box.events("mention_answer")
    assert event["outcome"] == "draft" and event["thread_messages"] == 2
    assert event["request_chars"] == len(REQUEST)
    assert event["answer_chars"] == len(ANSWER) and event["tool_calls"] >= 1


def test_a_timeout_still_records_the_tool_calls(box: Box, llm: Llm, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = mention_answer.read_receipt
    monkeypatch.setattr(mention_answer, "read_receipt", lambda receipt: replace(calls(receipt), unreadable=2))
    llm.hang = True
    monkeypatch.setattr(mention_answer, "_ANSWER_TIMEOUT", 0.5)
    assert box.run() == 1
    assert box.result()["reason"] == "timeout"
    (event,) = box.events("mention_answer")
    assert event["tool_calls"] >= 1 and event["tool_unreadable"] == 2
