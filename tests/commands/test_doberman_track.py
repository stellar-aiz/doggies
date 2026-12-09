"""自動整備の段 ``track``: 会話の記録から探し方の候補を見つけて残す（#3551）。

実 LLM は呼ばない。stage ``doberman-track`` の ``resolve`` を偽の backend に差し替え、host が起こす confined の子
（``confinement.reexec_confined``）は、子の印を立てて同じプロセスで ``patrol_all.run_child`` を呼ぶ偽物にする。
会話の記録は、共有のテストの部品で本物の書き手を使って書く。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import conversation_folders
from doggies.commands.doberman import context_mcp, doctor, patrol_all, stages, track
from doggies.domain.common.index import index_line
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.ports import TurnMetrics, TurnResult
from doggies.domain.doberman import track as rules
from doggies.services import confinement
from doggies.services.runlog import RunLog
from doggies.utils.object_id import new_id
from tests.commands.conversation_folder_fixtures import doberman_conversation, husky_requests

_NOW = datetime(2026, 11, 29, 12, 0)
_JST = timezone(timedelta(hours=9))
_FILE = Path(".doggies/doberman/track.json")
_LEDGER = Path(".doggies/doberman/patrol.json")
_USECASES = Path(".doggies/doberman/definitions/usecases")
_REPLY = "応答の本文の印"
_TITLE = "候補の題の印"
_REQUEST = "候補の頼みの印"
_TERM = "候補の言葉の印"


class _Fake:
    """偽の backend。``answer(prompt)`` の値を構造化出力で、``metrics`` を費用として返す。``error`` があれば落ちる。"""

    def __init__(
        self, answer=None, *, error: BaseException | None = None, delay: float = 0, metrics: TurnMetrics | None = None
    ) -> None:
        self.answer = answer or (lambda prompt: {"candidates": []})
        self.error, self.delay = error, delay
        self.metrics = metrics or TurnMetrics()
        self.prompts: list[str] = []

    def resolve(self, spec, *, ctx, backend_name):
        assert spec is stages.DOBERMAN_TRACK
        assert ctx.output_schema() == rules.SCHEMA and ctx.allowed_tools() == ()
        return _Session(self)


class _Session:
    def __init__(self, fake: _Fake) -> None:
        self.fake = fake

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.fake.prompts.append(prompt)
        if self.fake.delay:
            await asyncio.sleep(self.fake.delay)
        if self.fake.error is not None:
            raise self.fake.error
        return TurnResult(
            text="", session_id="s", structured_output=self.fake.answer(prompt), metrics=self.fake.metrics
        )


def _aliases(prompt: str, word: str) -> list[str]:
    """依頼文の中で ``word`` を含む発言のある会話の別名（同じ文の発言の参照もたどる）。"""
    shared = {}
    for block in prompt.split("<<<発言 ")[1:]:
        name = block.split("（", 1)[0]
        shared[f"[{name}]"] = block.split(">>>\n", 1)[1].split("\n<<</発言", 1)[0]
    found = []
    for block in prompt.split("<<<会話 ")[1:]:
        alias, body = block.split(">>>\n", 1)
        lines = body.split("\n<<</会話", 1)[0].splitlines()[1:]
        if any(word in shared.get(line[2:], line) for line in lines):
            found.append(alias)
    return found


def _candidate(aliases: list[str], **fields: object) -> dict:
    things = [{"name": _TERM, "match": []}]
    return {"title": _TITLE, "request": _REQUEST, "conversations": aliases, "type": "論点", "things": things} | fields


def _contract_answer(prompt: str) -> dict:
    return {"candidates": [_candidate(_aliases(prompt, "契約"))]}


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(track, "_now", lambda: _NOW)
    monkeypatch.setattr(patrol_all, "_now", lambda: _NOW.replace(tzinfo=_JST))


def _topics(project: Path, *rows: list[str]) -> None:
    """話題 ``rows``（1 件ごと）の付いた議事録を置く。整備が議事録の目次 ``ALL_INDEX.md`` に載せる（Issue #93）。"""
    folder = project / "1_Communication/Minutes"
    folder.mkdir(parents=True, exist_ok=True)
    for n, topics in enumerate(rows, 1):
        head = f"id: {new_id('minutes')}\ntitle: 定例\ndate: 2026-11-0{n}\ntopics: [{', '.join(topics)}]"
        (folder / f"2026110{n}_1000_定例.md").write_text(f"---\n{head}\n---\n本文\n", encoding="utf-8")


def _index_topics(project: Path) -> None:
    """整備を走らせないテストのために、議事録の目次 ``ALL_INDEX.md`` を直接置く（話題は ``project`` と同じ）。"""
    minutes = bundled_object_types().get("minutes")
    assert minutes is not None
    lines = [
        index_line(minutes, f"1_Communication/Minutes/2026110{n}_1000_定例.md", {"id": new_id("minutes"), "topics": t})
        for n, t in enumerate(([_TERM, "値上げ"], [_TERM]), 1)
    ]
    folder = project / ".doggies/index/minutes"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ALL_INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    _topics(project, [_TERM, "値上げ"], [_TERM])
    return project.resolve()


@pytest.fixture
def children(monkeypatch) -> list[list[str]]:
    """host が起こした子の argv（同じプロセスで ``patrol_all.run_child`` を呼ぶ）。"""
    started: list[list[str]] = []

    def reexec(argv, *, project_dir, backend_name, hydrate_globs):
        started.append(argv)
        assert hydrate_globs and all(glob.startswith(".doggies/chat/") for glob in hydrate_globs)
        target = argv[argv.index("--all-target") + 1]
        monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
        try:
            return patrol_all.run_child(str(project_dir), target=target, backend_name=backend_name, bury_run=None)
        finally:
            monkeypatch.delenv(confinement.IN_CONTAINER_ENV)

    monkeypatch.setattr(confinement, "reexec_confined", reexec)
    return started


def _use(monkeypatch, fake: _Fake) -> _Fake:
    monkeypatch.setattr(track, "resolve", fake.resolve)
    return fake


def _seed(project: Path, contract: int = 4, other: int = 2) -> list[str]:
    """契約書を探す頼みの会話を ``contract`` 個（2 発言ずつ）と、関係の無い会話を ``other`` 個。"""
    keys = []
    for i in range(contract):
        start = _NOW - timedelta(days=10 * (i + 1))
        requests = [(start, f"契約書の最新版を探して（{i}）"), (start + timedelta(hours=1), "条件の欄も見せて")]
        keys.append(husky_requests(project, requests, title=f"契約の確認 {i}", reply=_REPLY))
    for i in range(other):
        husky_requests(project, [(_NOW - timedelta(days=3 + i), f"挨拶文を直して {i}")], reply=_REPLY)
    return keys


def _run_all(project: Path) -> tuple[int, dict]:
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--all", "--json", "--backend", "claude"])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    assert lines, result.output
    return result.exit_code, lines[-1]["payload"]


def _document(project: Path) -> dict:
    return json.loads((project / _FILE).read_text(encoding="utf-8"))


def _events(project: Path) -> list[dict]:
    root = project / ".doggies/logs/doberman"
    return [
        json.loads(line)
        for run in sorted(root.iterdir())
        if (run / "events.jsonl").exists()
        for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]


def _named(project: Path, name: str) -> list[dict]:
    return [event["payload"] | {"_level": event.get("level")} for event in _events(project) if event["event"] == name]


def _runs(project: Path) -> list[Path]:
    return sorted((project / ".doggies/logs/doberman").iterdir())


# ---------------------------------------------------------------------------
# AC-1: 繰り返しの頼みから候補ができ、根拠は機械が数える
# ---------------------------------------------------------------------------


def test_ac1_repeated_requests_become_a_candidate_with_machine_counted_evidence(project, monkeypatch, children):
    keys = _seed(project)
    # LLM が数や期間を書いても使わない（schema に無い項目は機械が捨てる）
    fake = _use(monkeypatch, _Fake(lambda p: {"candidates": [_candidate(_aliases(p, "契約"), count=99)]}))
    code, payload = _run_all(project)
    assert (code, payload["outcome"]) == (0, "done")
    assert len(fake.prompts) == 1 and len(children) == 1
    (candidate,) = _document(project)["candidates"]
    evidence = candidate["evidence"]
    assert evidence["count"] == 4 and evidence["requests"] == 8
    assert sorted(item["key"] for item in evidence["conversations"]) == sorted(keys)
    assert evidence["first"] == (_NOW - timedelta(days=40)).date().isoformat()
    assert evidence["last"] == (_NOW - timedelta(days=10) + timedelta(hours=1)).date().isoformat()
    assert candidate["id"] == rules.candidate_id(frozenset(("husky", key) for key in keys))
    assert (candidate["title"], candidate["request"]) == (_TITLE, _REQUEST)
    assert (candidate["type"], candidate["things"]) == ("論点", [{"name": _TERM, "match": []}])
    assert "count" not in {k for k in candidate if k != "evidence"}
    assert not (project / _USECASES).exists()  # 定義は書かない


# ---------------------------------------------------------------------------
# AC-2: 根拠の足りない候補は落とし、落としたことを残す
# ---------------------------------------------------------------------------


def test_ac2_unknown_or_too_few_conversations_are_dropped_and_logged(project, monkeypatch, children):
    _seed(project)

    def answer(prompt: str) -> dict:
        found = _aliases(prompt, "契約")
        return {"candidates": [_candidate(found[:2] + ["c999"]), _candidate(["c500", "c501", "c502"])]}

    _use(monkeypatch, _Fake(answer))
    _run_all(project)
    assert _document(project)["candidates"] == []
    dropped = _named(project, "track_candidate_dropped")
    assert [(d["reason"], d["conversations"], d["unknown"]) for d in dropped] == [
        ("too_few_conversations", 2, 1),
        ("too_few_conversations", 0, 3),
    ]
    (written,) = _named(project, "track_written")
    assert (written["candidates"], written["dropped"]) == (0, 2)


# ---------------------------------------------------------------------------
# AC-3: 定義と目次は 1 バイトも変わらない
# ---------------------------------------------------------------------------


def _tree(project: Path) -> dict[str, bytes]:
    roots = [project / _USECASES, project / ".doggies/index"]
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for root in roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_ac3_definitions_and_indexes_are_untouched(project, monkeypatch, children):
    _seed(project)
    (project / _USECASES).mkdir(parents=True)
    (project / _USECASES / "other.md").write_text(
        "---\ndescription: 別の探し物\ntype: 論点\nthings:\n  - {name: 甲}\n---\n", encoding="utf-8"
    )
    _index_topics(project)
    (project / ".doggies/index/data").mkdir(parents=True)
    (project / ".doggies/index/other_INDEX.md").write_text("# 目次\n", encoding="utf-8")
    (project / ".doggies/index/data/ALL_INDEX.md").write_text("# 全部\n", encoding="utf-8")
    _use(monkeypatch, _Fake(_contract_answer))
    before = _tree(project)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        track.run_on_host(project, log, "claude")
    assert _document(project)["candidates"]
    assert _tree(project) == before


# ---------------------------------------------------------------------------
# AC-4: 会話が増えていなければ LLM も子も起こさない
# ---------------------------------------------------------------------------


def test_ac4_no_new_requests_skip_the_llm(project, monkeypatch, children):
    _seed(project)
    _use(monkeypatch, _Fake(_contract_answer))
    _run_all(project)
    assert len(children) == 1

    def forbidden(*args, **kwargs):
        raise AssertionError("LLM を呼んだ")

    monkeypatch.setattr(track, "resolve", forbidden)
    code, payload = _run_all(project)
    assert (code, payload["outcome"], len(children)) == (0, "done", 1)
    assert [e["reason"] for e in _named(project, "track_skipped")] == ["unchanged"]


def test_ac4_too_few_conversations_skip_the_llm(project, monkeypatch, children):
    _seed(project, contract=1, other=1)
    monkeypatch.setattr(track, "resolve", lambda *a, **k: pytest.fail("LLM を呼んだ"))
    _run_all(project)
    assert children == [] and not (project / _FILE).exists()
    assert [e["reason"] for e in _named(project, "track_skipped")] == ["too_few_conversations"]


def test_ac4_a_new_request_runs_the_llm_again(project, monkeypatch, children):
    _seed(project)
    fake = _use(monkeypatch, _Fake(_contract_answer))
    _run_all(project)
    husky_requests(project, [(_NOW - timedelta(hours=1), "新しい頼み")])
    _run_all(project)
    assert len(fake.prompts) == 2


def _analysis_due(project: Path, when: datetime) -> bool:
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-due") as log:
        return track.is_due(project, log, now=when.replace(tzinfo=_JST))


def test_automatic_analysis_reads_no_unchanged_conversations_after_seven_days(project, monkeypatch, children):
    _seed(project)
    _use(monkeypatch, _Fake())
    _run_all(project)
    monkeypatch.setattr(conversation_folders, "read_requests", lambda *a, **k: pytest.fail("会話本文を読んだ"))
    assert not _analysis_due(project, _NOW)
    assert not _analysis_due(project, _NOW + timedelta(days=7))
    assert len(children) == 1


def test_automatic_analysis_waits_seven_days_even_for_a_conversation_arriving_during_analysis(
    project, monkeypatch, children
):
    _seed(project)

    def answer(prompt: str) -> dict:
        assert "分析中に到着" not in prompt
        # 既に読んだ会話と同じ秒でも未判定の会話として残る。
        husky_requests(project, [(_NOW - timedelta(days=3), "分析中に到着")])
        return {"candidates": []}

    _use(monkeypatch, _Fake(answer))
    _run_all(project)
    previous = _document(project)["read"]
    when = _NOW + timedelta(days=7)
    with monkeypatch.context() as patch:
        patch.setattr(conversation_folders, "read_requests", lambda *a, **k: pytest.fail("会話本文を読んだ"))
        assert not _analysis_due(project, when - timedelta(seconds=1))
    assert _analysis_due(project, when)
    assert _document(project)["read"] == previous
    monkeypatch.setattr(track, "_now", lambda: when)
    monkeypatch.setattr(track, "review", lambda *a: pytest.fail("会話だけの整備で定義を見直した"))
    fake = _use(monkeypatch, _Fake())
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        track.run_on_host(project, log, "claude", due_checked=True, review_needed=False)
    (prompt,) = fake.prompts
    assert "分析中に到着" in prompt
    assert len(children) == 2 and not _analysis_due(project, when + timedelta(days=7))


@pytest.mark.parametrize("legacy", [False, True])
def test_automatic_noop_remembers_already_checked_conversations(project, monkeypatch, children, legacy):
    _seed(project, contract=4 if legacy else 1, other=0)
    if legacy:
        _use(monkeypatch, _Fake())
        _run_all(project)
        document = _document(project)
        del document["read"]["request_files"], document["read"]["request_marks"]
        (project / _FILE).write_text(json.dumps(document), encoding="utf-8")
    previous = _document(project)["read"] if legacy else None
    when = _NOW + timedelta(days=7)
    assert not _analysis_due(project, when)
    assert _document(project)["read"] == previous
    monkeypatch.setattr(conversation_folders, "read_requests", lambda *a, **k: pytest.fail("会話本文を再読込した"))
    assert not _analysis_due(project, when + timedelta(days=7))


# ---------------------------------------------------------------------------
# AC-5: 依頼文に入る物
# ---------------------------------------------------------------------------


def test_ac5_prompt_holds_only_requests_titles_definitions_and_declined(project, monkeypatch, children):
    long = "あ" * 299 + "切る前" + "切った後の印"
    husky_requests(
        project,
        [
            (_NOW - timedelta(days=1, minutes=10 - i), text)
            for i, text in enumerate([long, "2", "3", "4", "5", "六番目の印"])
        ],
        title="長い会話の題",
        reply=_REPLY,
    )
    for i in range(3):
        husky_requests(project, [(_NOW - timedelta(days=2, minutes=i), "議事録を作って")], reply=_REPLY)
    husky_requests(project, [(_NOW - timedelta(days=91), "期間の外の印")])
    doberman_conversation(project, _NOW, 1, prompt="自分の会話の印")
    (project / _USECASES).mkdir(parents=True)
    (project / _USECASES / "kept.md").write_text(
        "---\ndescription: 既にある定義の題の印\ntype: 論点\nthings:\n  - {name: 甲}\n---\n", encoding="utf-8"
    )
    declined = {"id": "t" + "0" * 12, "title": "断った候補の題の印", "request": "断った頼み", "conversations": []}
    (project / _FILE).parent.mkdir(parents=True, exist_ok=True)
    (project / _FILE).write_text(
        json.dumps({"format": 2, "read": None, "candidates": [], "declined": [declined]}), encoding="utf-8"
    )
    fake = _use(monkeypatch, _Fake())
    _run_all(project)
    (prompt,) = fake.prompts
    assert "長い会話の題" in prompt and "既にある定義の題の印" in prompt and "断った候補の題の印" in prompt
    assert "あ" * 299 + "切" in prompt and "切る前" not in prompt
    for absent in (_REPLY, "六番目の印", "期間の外の印", "自分の会話の印"):
        assert absent not in prompt
    # まったく同じ文の発言は 1 回だけ載り、会話の数が添えられる
    assert prompt.count("議事録を作って") == 1 and "同じ文が 3 会話にある" in prompt
    assert "202" not in prompt  # 日時は載せない


def test_ac5_at_most_200_conversations_are_sent(project, monkeypatch, children):
    for i in range(205):
        husky_requests(project, [(_NOW - timedelta(minutes=i + 1), f"頼み {i:03d}")])
    fake = _use(monkeypatch, _Fake())
    _run_all(project)
    (prompt,) = fake.prompts
    assert prompt.count("<<<会話 ") == 200 and "頼み 199" in prompt and "頼み 200" not in prompt
    (collected,) = _named(project, "track_collected")[-1:]
    assert (collected["conversations"], collected["kept"], collected["trimmed"]) == (205, 200, 5)


def test_ac5_the_byte_budget_drops_the_oldest_conversations():
    conversations = [
        rules.Conversation("k", f"sk1-{i}", None, ((_NOW - timedelta(hours=i), f"{i:03d}" + "字" * 290),))
        for i in range(250)
    ]
    collected = rules.collect(conversations, _NOW)
    assert collected.request_bytes() <= rules.REQUESTS_BUDGET_BYTES
    assert 0 < collected.kept < 250 and collected.trimmed == 250 - collected.kept
    kept_keys = [c.key for c in collected.aliases.values()]
    assert kept_keys == [f"sk1-{i}" for i in range(collected.kept)]  # 新しい方から残る


# ---------------------------------------------------------------------------
# AC-6: 断った候補は渡され、同じ鍵の組（とその一部）は載らない
# ---------------------------------------------------------------------------


def test_ac6_declined_candidates_are_passed_and_not_proposed_again(project, monkeypatch, children):
    _seed(project)
    fake = _use(monkeypatch, _Fake(_contract_answer))
    _run_all(project)
    (candidate,) = _document(project)["candidates"]
    result = context_mcp.DobermanTools(project).call("usecase", {"command": "decline", "candidate": candidate["id"]})
    assert result["ok"] and result["outcome"] == "declined" and result["remaining"] == 0
    husky_requests(project, [(_NOW - timedelta(hours=1), "関係の無い新しい頼み")])

    def answer(prompt: str) -> dict:
        found = _aliases(prompt, "契約")
        return {"candidates": [_candidate(found), _candidate(found[:3])]}

    fake.answer = answer
    _run_all(project)
    assert _TITLE in fake.prompts[-1].split("# 利用者が断った候補", 1)[1]
    document = _document(project)
    assert document["candidates"] == [] and [d["id"] for d in document["declined"]] == [candidate["id"]]
    assert [d["reason"] for d in _named(project, "track_candidate_dropped")] == ["declined", "declined"]


# ---------------------------------------------------------------------------
# AC-7: 段の失敗は自動整備の結果を変えない
# ---------------------------------------------------------------------------


def _stable(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key not in ("run_id", "started_at", "finished_at")}


@pytest.mark.parametrize(
    ("fake", "reason"),
    [
        (_Fake(error=RuntimeError("boom")), "call_failed"),
        (_Fake(lambda p: {"wrong": []}), "invalid_output"),
        (_Fake(delay=1), "timeout"),
    ],
)
def test_ac7_a_failing_stage_keeps_the_patrol_result(tmp_path, monkeypatch, children, fake, reason):
    monkeypatch.setattr(track, "TIMEOUT_SECONDS", 0.05)
    without = tmp_path / "without"
    without.mkdir()
    _seed(without)
    with monkeypatch.context() as patch:
        patch.setattr(track, "run_on_host", lambda *a, **k: None)
        expected = _run_all(without)
    project = tmp_path / "with"
    project.mkdir()
    _seed(project)
    _use(monkeypatch, fake)
    code, payload = _run_all(project)
    assert (code, _stable(payload)) == (expected[0], _stable(expected[1]))
    assert _stable(json.loads((project / _LEDGER).read_text())["last"]) == _stable(
        json.loads((without / _LEDGER).read_text())["last"]
    )
    (failed,) = _named(project, "track_failed")
    assert failed["reason"] == reason and failed["_level"] == "error"
    assert not (project / _FILE).exists()  # 印は進めない（翌週にやり直す）
    reports = [doctor.inspect_run(project, run) for run in _runs(project)]
    child = next(r for r in reports if "track_failed" in r["failures"])
    host = next(r for r in reports if any(e["event"] == "track_child_exited" for e in r.get("events", ())))
    assert "track_failed" not in host["failures"] and child is not host


@pytest.mark.parametrize(
    ("backend_reason", "reason"),
    [("provider_spend_limit", "provider_limit"), ("provider_rate_limited", "provider_rate_limited")],
)
def test_ac7_provider_limit_is_named(project, monkeypatch, children, backend_reason, reason):
    """利用上限（#3489）と提供元の混雑（429、#32）は、整備のタグ付けと同じ名前で残す。"""

    class Limit(Exception):
        pass

    error = Limit()
    error.reason = backend_reason  # type: ignore[attr-defined]
    _seed(project)
    _use(monkeypatch, _Fake(error=error))
    code, payload = _run_all(project)
    assert (code, payload["outcome"]) == (0, "done")
    assert [e["reason"] for e in _named(project, "track_failed")] == [reason]


def test_ac7_an_unreadable_candidates_file_is_left_alone(project, monkeypatch, children):
    _seed(project)
    (project / _FILE).parent.mkdir(parents=True, exist_ok=True)
    (project / _FILE).write_text('{"format": 2}', encoding="utf-8")
    monkeypatch.setattr(track, "resolve", lambda *a, **k: pytest.fail("LLM を呼んだ"))
    code, payload = _run_all(project)
    assert (code, payload["outcome"]) == (0, "done")
    assert (project / _FILE).read_text(encoding="utf-8") == '{"format": 2}'
    # 見直し（#3559）も同じファイルを読めずに止まり、上書きしない
    assert [(e["reason"], e["detail"]) for e in _named(project, "track_failed")] == [
        ("review_failed", "invalid_shape"),
        ("candidates_unreadable", "invalid_shape"),
    ]


def test_patrol_unfinished_still_runs_the_stage(project, monkeypatch, children):
    """自動整備が未了（unfinished）で終わっても段は動く。結果は未了のまま。"""
    _seed(project)
    fake = _use(monkeypatch, _Fake(_contract_answer))

    def halted(project, log, last, target, backend_name):
        last["targets"][target]["state"] = "halted"
        last["reason"] = "child_exit"
        return last

    _index_topics(project)  # 議事録の整備は止まるので、目次は先に置く
    monkeypatch.setattr(patrol_all, "TARGETS", ("minutes",))
    monkeypatch.setattr(patrol_all.patrol, "needs_llm", lambda *a, **k: True)
    monkeypatch.setattr(patrol_all, "_run_child", halted)
    code, payload = _run_all(project)
    assert (code, payload["outcome"], payload["reason"]) == (1, "unfinished", "child_exit")
    assert len(fake.prompts) == 1 and _document(project)["candidates"]


# ---------------------------------------------------------------------------
# #3596: 子の LLM の費用とトークンを RunLog に残す
# ---------------------------------------------------------------------------

_METRICS = TurnMetrics(total_cost_usd=0.25, input_tokens=1200, output_tokens=80, duration_api_ms=900, num_turns=1)


def _run_events(run: Path, name: str) -> list[dict]:
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [event for line in lines if (event := json.loads(line))["event"] == name]


def _child_run(project: Path) -> Path:
    """``patrol_all_started`` の target が track の子の run。"""
    (run,) = [
        run
        for run in _runs(project)
        if any(e["payload"].get("target") == track.TARGET for e in _run_events(run, "patrol_all_started"))
    ]
    return run


def _summary(run: Path) -> dict:
    return json.loads((run / "summary.json").read_text(encoding="utf-8"))


def test_3596_child_records_one_turn_metrics(project, monkeypatch, children):
    """AC-1・AC-2: 子の run に turn_metrics が 1 件残り、summary の合計に入る。host の run には無い。"""
    _seed(project)
    _use(monkeypatch, _Fake(_contract_answer, metrics=_METRICS))
    _run_all(project)
    child = _child_run(project)
    (event,) = _run_events(child, "turn_metrics")
    payload = event["payload"]
    assert event["stage"] == "track"
    assert (payload["cost_usd"], payload["input_tokens"], payload["output_tokens"]) == (0.25, 1200, 80)
    summary = _summary(child)
    assert (summary["turn_count"], summary["total_cost_usd"], summary["total_duration_api_ms"]) == (1, 0.25, 900)
    assert (summary["total_input_tokens"], summary["total_output_tokens"]) == (1200, 80)
    assert len(_named(project, "turn_metrics")) == 1


def test_3596_timeout_leaves_no_turn_metrics(project, monkeypatch, children):
    """AC-3: LLM が打ち切られたら turn_metrics は無く、track_failed は従来どおり。"""
    monkeypatch.setattr(track, "TIMEOUT_SECONDS", 0.05)
    _seed(project)
    _use(monkeypatch, _Fake(delay=1, metrics=_METRICS))
    _run_all(project)
    assert not _named(project, "turn_metrics")
    (failed,) = _named(project, "track_failed")
    assert (failed["reason"], failed["_level"]) == ("timeout", "error")
    assert "turn_count" not in _summary(_child_run(project))


def test_3596_invalid_output_still_records_turn_metrics(project, monkeypatch, children):
    """LLM が応答した後の失敗（形の違う出力）は、費用が掛かっているので記録する。"""
    _seed(project)
    _use(monkeypatch, _Fake(lambda p: {"wrong": []}, metrics=_METRICS))
    _run_all(project)
    assert [e["reason"] for e in _named(project, "track_failed")] == ["invalid_output"]
    assert len(_named(project, "turn_metrics")) == 1
    assert _summary(_child_run(project))["total_cost_usd"] == 0.25


def test_3596_doctor_reads_the_child_run_with_its_cost(project, monkeypatch, children):
    """AC-4: turn_metrics は子の run の診断を変えず、費用は summary.json の合計で読める。"""
    _seed(project)
    _use(monkeypatch, _Fake(_contract_answer, metrics=_METRICS))
    _run_all(project)
    child = _child_run(project)
    report = doctor.inspect_run(project, child)
    assert report["result"] == "completed" and report["failures"] == []
    assert _summary(child)["total_cost_usd"] == 0.25


# ---------------------------------------------------------------------------
# AC-10: ログの語彙と、本文を出さないこと
# ---------------------------------------------------------------------------


def test_ac10_events_are_in_the_vocabulary_and_carry_no_text(project, monkeypatch, children):
    _seed(project)
    _use(monkeypatch, _Fake(_contract_answer))
    _run_all(project)
    (candidate,) = _document(project)["candidates"]
    tools = context_mcp.DobermanTools(project)
    assert tools.call("usecase", {"command": "decline", "candidate": candidate["id"]})["ok"]
    names = {event["event"] for event in _events(project)}
    stage = {name for name in names if name.startswith(("track_", "usecase_candidate_"))}
    assert {"track_collected", "track_child_exited", "track_written", "usecase_candidate_declined"} <= stage
    assert stage <= set(doctor._VOCABULARY)
    logs = "".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (project / ".doggies/logs").rglob("*")
        if path.is_file()
    )
    for text in ("契約書の最新版", "条件の欄", "契約の確認", _REPLY, _TITLE, _REQUEST, _TERM):
        assert text not in logs


# ---------------------------------------------------------------------------
# sniff: 候補の件数（PR 2 が読む）
# ---------------------------------------------------------------------------


def _sniff(project: Path, *args: str) -> list[dict]:
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(project), "--json", *args])
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]


def test_sniff_reports_the_candidate_count(project):
    assert _sniff(project)[-1]["payload"]["track"] == {"candidates": 0, "reviews": 0, "proposals": []}
    (project / _FILE).parent.mkdir(parents=True)
    candidates = [{"id": f"t{i:012x}", "title": "t", "request": "r", "things": [], "evidence": {}} for i in range(2)]
    (project / _FILE).write_text(
        json.dumps({"format": 2, "read": None, "candidates": candidates, "declined": []}), encoding="utf-8"
    )
    lines = _sniff(project, "--progress")
    expected = {
        "candidates": 2,
        "reviews": 0,
        "proposals": [{"id": item["id"], "kind": "unavailable", "titles": ["t"]} for item in candidates],
    }
    assert lines[0]["event"] == "sniff_unreviewed"
    assert lines[0]["payload"]["track"] == lines[-1]["payload"]["track"] == expected
    assert _named(project, "track_sniff_partial")[-1]["proposal_ids"] == [item["id"] for item in candidates]
    (project / _FILE).write_text("{", encoding="utf-8")
    assert _sniff(project)[-1]["payload"]["track"] == {"error": "JSONDecodeError"}
    assert [e["reason"] for e in _named(project, "track_sniff_failed")] == ["JSONDecodeError"]


def test_sniff_lists_saved_proposals_without_starting_chat(project, monkeypatch):
    source = project / _FILE
    source.parent.mkdir(parents=True)
    document = {
        "format": 2,
        "read": None,
        "declined": [],
        "candidates": [
            {
                "id": "t1",
                "title": "Decisions",
                "request": "Find decisions",
                "type": "論点",
                "things": [{"name": "private term", "match": ["other"]}],
                "evidence": {"count": 3, "first": "2026-11-01", "last": "2026-11-20", "conversations": ["private key"]},
            }
        ],
        "reviews": [
            {"id": "r1", "kind": "no_hits", "usecases": [{"name": "old", "title": "Old reports", "sha256": "secret"}]},
            {
                "id": "r2",
                "kind": "same_hits",
                "usecases": [
                    {"name": "a", "title": "Weekly", "sha256": "secret"},
                    {"name": "b", "sha256": "secret"},
                ],
            },
            {"id": "r3", "usecases": [{"name": "partial", "title": "Partial review", "sha256": "secret"}]},
        ],
    }
    source.write_text(json.dumps(document), encoding="utf-8")
    before = source.read_bytes()

    def unexpected_call(*args, **kwargs):
        pytest.fail("sniff must not resolve an LLM backend")

    monkeypatch.setattr("doggies.commands.doberman.track.resolve", unexpected_call)
    lines = _sniff(project, "--progress")
    expected = {
        "candidates": 1,
        "reviews": 3,
        "proposals": [
            {
                "id": "t1",
                "kind": "candidate",
                "title": "Decisions",
                "request": "Find decisions",
                "count": 3,
                "first": "2026-11-01",
                "last": "2026-11-20",
                "type": "論点",
                "things": [{"name": "private term", "match": ["other"]}],
            },
            # 会話の start と同じ写し（#3714）。Desktop は使わない names・hits も載る
            {"id": "r1", "kind": "no_hits", "titles": ["Old reports"], "names": ["old"], "hits": None},
            {"id": "r2", "kind": "same_hits", "titles": ["Weekly", "b"], "names": ["a", "b"], "hits": None},
            {"id": "r3", "kind": "unavailable", "titles": ["Partial review"], "names": ["partial"], "hits": None},
        ],
    }
    assert lines[0]["payload"]["track"] == lines[-1]["payload"]["track"] == expected
    assert source.read_bytes() == before


def test_ac2_candidates_over_the_limit_are_dropped_and_logged(project, monkeypatch, children):
    """LLM が 4 件以上返しても 3 件までしか見ない。超えた分は落としたことを残す（文面は残さない）。"""
    _seed(project)

    def answer(prompt: str) -> dict:
        found = _aliases(prompt, "契約")
        return {"candidates": [_candidate(found[:n], title=f"{_TITLE}{n}") for n in (2, 2, 2, 4, 4)]}

    _use(monkeypatch, _Fake(answer))
    _run_all(project)
    assert _document(project)["candidates"] == []  # 4 件目（根拠の足りる候補）も見ない
    reasons = [d["reason"] for d in _named(project, "track_candidate_dropped")]
    assert reasons == ["over_limit", "over_limit", *["too_few_conversations"] * 3]
    (written,) = _named(project, "track_written")
    assert written["dropped"] == 5


# ---------------------------------------------------------------------------
# Issue #93: 物の名前と当てる言葉は目次で使われている話題から選ばせ、機械が絞る
# ---------------------------------------------------------------------------


def test_ac14_things_are_narrowed_to_topics_in_use_and_candidates_without_them_are_dropped(
    project, monkeypatch, children
):
    _seed(project)

    def answer(prompt: str) -> dict:
        found = _aliases(prompt, "契約")
        things = [
            {"name": "抽象の名前", "match": ["値上げ", "使われていない言葉", "ＩＮＤＥＸに無い"]},
            {"name": _TERM, "match": []},
            {"name": "どこにも無い物", "match": ["使われていない言葉"]},
            {"name": f" {_TERM} ", "match": []},  # 名前が重なる物は 1 つにする
        ]
        empty = [{"name": "どこにも無い物", "match": ["無い言葉"]}]
        return {
            "candidates": [
                _candidate(found, things=things),
                _candidate(found[:3], title="物が残らない候補", things=empty),
            ]
        }

    fake = _use(monkeypatch, _Fake(answer))
    _run_all(project)
    (prompt,) = fake.prompts
    assert f"# 目次で使われている話題（2 件、使われた数の多い順）\n\n- {_TERM}（2）\n- 値上げ（1）\n" in prompt
    (candidate,) = _document(project)["candidates"]
    assert candidate["things"] == [{"name": "抽象の名前", "match": ["値上げ"]}, {"name": _TERM, "match": []}]
    assert [d["reason"] for d in _named(project, "track_candidate_dropped")] == ["no_topics"]
    (topics,) = _named(project, "track_topics")
    assert (topics["rows"], topics["topics"], topics["max_topics"]) == (2, 2, rules.MAX_TOPICS)
    assert "track_topics" in doctor._VOCABULARY


def test_topics_are_capped_and_ordered_by_use():
    rows = [("甲", "乙"), ("乙", "ｂ"), ("Ｂ", "乙", "乙")] + [(f"語{n}",) for n in range(rules.MAX_TOPICS + 5)]
    counts = rules.topic_counts(rows)
    assert counts[:2] == [("乙", 3), ("ｂ", 2)] and len(counts) == rules.MAX_TOPICS


def test_an_unreadable_index_fails_the_child_without_calling_the_llm(project, monkeypatch, children, tmp_path):
    _seed(project)
    outside = tmp_path / "outside.md"
    outside.write_text("", encoding="utf-8")
    index = project / ".doggies/index/minutes/ALL_INDEX.md"
    index.parent.mkdir(parents=True)
    index.symlink_to(outside)
    fake = _use(monkeypatch, _Fake(_contract_answer))
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        track.run_on_host(project, log, "claude")
    assert fake.prompts == []
    assert "index_unreadable" in [e["reason"] for e in _named(project, "track_failed")]
