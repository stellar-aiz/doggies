"""listen / join の host broker + persistent worker 分割（#913 S1e / #981 S5b / #1438）のテスト。

検証対象（live audio / 実 LLM / 実 confinement なし。enforcement 固有の起動テストは
test_bwrap.py / test_seatbelt.py / test_windows.py 側に置く）:
- listen_ipc.OffsetTailReader: 完全 ``\\n`` 終端行だけを yield / 部分行レース防止 / offset で二重消費しない
- listen_ipc.LineAppender: 1 単位 = 1 行の追記
- listen_ipc.watch_stop_sentinel: 停止センチネルファイルの出現検知（Windows 向け。#981 S5b）
- worker の 観測 events → worker-events.jsonl sink ポンプ
- host の worker-events.jsonl tail → TUI / wire（Slack / 会議チャットへは出さない。#3185）
- ``shepherd listen-worker`` の生成 argv が実 click CLI に通る（``DIR`` は位置引数。``--dir`` は失敗）
- broker の graceful-stop: astop → wait（enforcement 非依存。``FakeConfinedWorker`` で検証）
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from doggies.commands.shepherd import listen
from doggies.commands.shepherd.adapters import _FileTranscriptStore
from doggies.commands.shepherd.stop_log import WorkerStopLog
from doggies.commands.shepherd.listen_ipc import (
    LineAppender,
    OffsetTailReader,
    event_from_json_line,
    watch_stop_sentinel,
)
from doggies.domain.shepherd.types import DEFAULT_LANGUAGE
from doggies.services.runlog_paths import project_logs

from .conftest import FakeConfinedWorker, read_runlog_events, write_worker_runlog


# ---------------------------------------------------------------------------
# OffsetTailReader: 完全行 tail / 部分行レース防止 / offset
# ---------------------------------------------------------------------------


def test_tail_reader_empty_file_yields_nothing(tmp_path):
    r = OffsetTailReader(tmp_path / "absent.txt")
    assert r.read_new_lines() == []  # writer がまだ書いていない


def test_tail_reader_yields_only_complete_lines(tmp_path):
    """改行終端の完全行だけを返し、末尾の部分行は次回まで持ち越す（writer の途中 flush を途中で食わない）。"""
    p = tmp_path / "t.txt"
    r = OffsetTailReader(p)
    p.write_bytes(b"alpha\nbeta\npartial-no-newline")
    assert r.read_new_lines() == ["alpha", "beta"]
    # 部分行ぶん offset を進めていない（"alpha\nbeta\n" の 11 バイトだけ消費）
    assert r.offset == len(b"alpha\nbeta\n")


def test_tail_reader_completes_held_partial_line(tmp_path):
    """前回持ち越した部分行は、改行が追記された次回に完全行として返る。"""
    p = tmp_path / "t.txt"
    r = OffsetTailReader(p)
    p.write_bytes(b"a\nb\npart")
    assert r.read_new_lines() == ["a", "b"]
    with open(p, "ab") as f:
        f.write(b"ial-done\nc\n")
    assert r.read_new_lines() == ["partial-done", "c"]


def test_tail_reader_no_double_consume(tmp_path):
    """同じ行は二度返さない（offset 追跡）。二度目の read は空。"""
    p = tmp_path / "t.txt"
    r = OffsetTailReader(p)
    p.write_bytes(b"one\ntwo\n")
    assert r.read_new_lines() == ["one", "two"]
    assert r.read_new_lines() == []  # 新規 bytes なし
    with open(p, "ab") as f:
        f.write(b"three\n")
    assert r.read_new_lines() == ["three"]  # 増分だけ


def test_tail_reader_multibyte_utf8_at_boundary(tmp_path):
    """UTF-8 マルチバイト文字を含む完全行も壊れず decode される。"""
    p = tmp_path / "t.txt"
    r = OffsetTailReader(p)
    p.write_bytes("発話あり\nもう一行\n".encode("utf-8"))
    assert r.read_new_lines() == ["発話あり", "もう一行"]


# ---------------------------------------------------------------------------
# LineAppender + advice (de)serialize round-trip
# ---------------------------------------------------------------------------


def test_line_appender_writes_newline_terminated_units(tmp_path):
    p = tmp_path / "worker-events.jsonl"
    ap = LineAppender(p)
    ap.append_line('{"a":1}')
    ap.append_line('{"b":2}')
    assert p.read_text(encoding="utf-8") == '{"a":1}\n{"b":2}\n'


def test_line_appender_collapses_embedded_newlines(tmp_path):
    """単位境界を壊さないため、テキスト中の改行は 1 単位内へ畳む。"""
    p = tmp_path / "a.jsonl"
    LineAppender(p).append_line("line\nwith\nnewlines")
    assert p.read_text(encoding="utf-8") == "line with newlines\n"


# ---------------------------------------------------------------------------
# watch_stop_sentinel: 停止センチネルファイルの出現検知（#981 S5b）
# ---------------------------------------------------------------------------


async def test_watch_stop_sentinel_sets_stop_when_file_appears(tmp_path):
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    stop = asyncio.Event()
    task = asyncio.create_task(watch_stop_sentinel(session_dir, stop, sentinel_name="stop.signal", poll_s=0.05))
    await asyncio.sleep(0.02)
    assert not stop.is_set()  # センチネルはまだ無い

    (session_dir / "stop.signal").touch()
    await asyncio.wait_for(stop.wait(), timeout=2.0)
    assert stop.is_set()
    await task  # poll ループが自己終了することの確認


async def test_watch_stop_sentinel_exits_promptly_when_stop_set_elsewhere(tmp_path):
    """他の経路（signal 等）で ``stop`` が立った場合も、poll ループは即座に抜ける。"""
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    stop = asyncio.Event()
    task = asyncio.create_task(watch_stop_sentinel(session_dir, stop, sentinel_name="stop.signal", poll_s=5.0))
    await asyncio.sleep(0.02)
    stop.set()
    await asyncio.wait_for(task, timeout=1.0)  # poll_s=5.0 を待たずに即抜けること


# ---------------------------------------------------------------------------
# IPC end-to-end: worker が書いた観測 event を host が tail する
# ---------------------------------------------------------------------------


class _CallRecordingTui:
    """``_dispatch`` が呼ぶ TUI メソッドを名前ごとに記録する最小ダブル。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.statuses: list[str] = []

    def __getattr__(self, name):
        def _record(*_a, **_k):
            self.calls.append(name)

        return _record

    def append_status(self, text: str, *_a, **_k) -> None:
        self.statuses.append(text)


async def test_worker_events_tail_skips_corrupt_and_legacy_lines(tmp_path):
    """壊れた行と ``"event"`` キーの無い行（#3185 より前の助言行）は skip し、後続の観測 event は届く。"""
    session_dir = tmp_path / "sess"
    session_dir.mkdir()
    path = listen._worker_events_path(session_dir)
    with open(path, "w", encoding="utf-8") as f:
        f.write("garbage-not-json\n")
        f.write('{"step_number":1,"step_name":"s","advice":{"kind":"keep_standby","reason":"on_track"}}\n')
        f.write('{"event":"thinking"}\n')

    tui = _CallRecordingTui()
    reader = OffsetTailReader(path)
    stop = asyncio.Event()
    stop.set()  # 末尾を 1 回拾って即終了
    await listen._tail_worker_events(reader, stop, tui=tui)  # type: ignore[arg-type]

    assert tui.calls == ["set_thinking"]
    assert reader.read_new_lines() == []  # offset が末尾まで進み、二重表示しない


# ---------------------------------------------------------------------------
# worker 側ポンプ: 観測 events → worker-events.jsonl
# ---------------------------------------------------------------------------


async def test_sink_writes_seam_events_and_ignores_others(tmp_path):
    """worker の sink ポンプは seam 対象の観測 event を書き、対象外（Info 等）は無視する（#1352）。"""
    from doggies.domain.shepherd.events import Info, Thinking

    advice_path = tmp_path / "worker-events.jsonl"
    appender = LineAppender(advice_path)
    events: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()

    await events.put(Thinking())
    await events.put(Info(message="noise"))

    task = asyncio.create_task(listen._sink_worker_events(events, appender, stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=1.0)

    lines = advice_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1  # Thinking（Info は書かれない）
    assert json.loads(lines[0]) == {"event": "thinking"}


# ---------------------------------------------------------------------------
# worker 統合: domain chat spine（LLM mock）→ worker-events.jsonl / chat-reply.jsonl
# ---------------------------------------------------------------------------


class _WorkerFakeRuntime:
    """``_run_chat_only_spine`` を駆動する最小 ShepherdRuntime。LLM turn を mock する。

    実音声・実 confinement・実 LLM なしで worker の chat spine が IPC ファイルを書くことを検証する。
    """

    _PRE_OK = (
        '{"root_question":"Q?","day_one_hypothesis":["H"],"recent_decisions":["d"],'
        '"suggested_agenda":["A?"],"position_to_agenda":[{"position":"P","reasons":["r"]}]}'
    )

    def __init__(self) -> None:
        self.chat_questions: list[str] = []

    # --- accessors ---
    @property
    def abs_dir(self):
        return Path("/work")

    @property
    def session_ts(self) -> str:
        return "ts"

    @property
    def backend_name(self) -> str:
        return "claude"

    @property
    def language(self) -> str:
        return DEFAULT_LANGUAGE

    # --- LLM ---
    async def pre_meeting(self):
        from doggies.domain.common.ports import TurnResult

        return TurnResult(session_id="pre", text=self._PRE_OK)

    async def pre_meeting_repair(self, invalid_response: str):
        from doggies.domain.common.ports import TurnResult

        return TurnResult(session_id="repair", text="")

    async def chat(self, question: str):
        from doggies.domain.common.ports import TurnResult

        self.chat_questions.append(question)
        return TurnResult(session_id="chat", text=f"応答: {question}")


class _RecordingBackend:
    """開閉を ``log`` に記録するだけの backend（LLM なし）。"""

    def __init__(self, name: str, log: list[str]) -> None:
        self._name = name
        self._log = log

    async def __aenter__(self):
        self._log.append(f"{self._name}:open")
        return self

    async def __aexit__(self, *exc) -> None:
        self._log.append(f"{self._name}:close")


async def test_worker_closes_pre_meeting_backend_when_stopped_without_meeting_turns(tmp_path, monkeypatch):
    """会議中のターンが一度も無いまま止まっても、worker は pre-meeting の backend を閉じる（#2493 F-6）。

    pre-meeting の backend は最初の chat ターンで閉じる設計なので、質問の無い会議では
    worker の終了まで開いたまま残る。Windows ではその ``claude.exe`` の読み取りスレッドが worker の終了を塞ぎ、
    host が後処理に進めなかった。in-process 経路と同じく、worker も終了時に gateway を閉じる。
    """
    log: list[str] = []
    monkeypatch.setattr(
        "doggies.commands.shepherd.adapters.build_pre_meeting_backend",
        lambda *a, **k: _RecordingBackend("pre", log),
    )

    async def _pre_meeting_then_stop(runtime, events, stop, *, chat_inbound=None):
        # pre-meeting だけ走り、会議中のターン（chat）が無いまま停止する会議。
        await runtime._gateway._ensure_pre_backend()
        stop.set()

    monkeypatch.setattr(listen, "_run_chat_only_spine", _pre_meeting_then_stop)

    session_ts = "20260101-120000"
    (tmp_path / ".doggies" / "sessions" / session_ts).mkdir(parents=True)
    config = listen.ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts=session_ts,
        agent="shepherd",
        slack_enabled=False,
        backend_name="claude",
        join_url=None,
        language=DEFAULT_LANGUAGE,
    )

    await asyncio.wait_for(
        listen._listen_worker(config, abs_dir=tmp_path, telemetry=None, backend_name="claude"),
        timeout=10,
    )

    assert "pre:close" in log, f"pre-meeting の backend が閉じられていない: {log}"
    # 開くのは pre-meeting の backend だけ。会議中の段の backend（turn を取らない LLM の process）は
    # #3185 で開かなくなった。
    assert log == ["pre:open", "pre:close"]


def _stop_config(tmp_path: Path):
    session_ts = "20260101-120000"
    (tmp_path / ".doggies" / "sessions" / session_ts).mkdir(parents=True)
    return listen.ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts=session_ts,
        agent="shepherd",
        slack_enabled=False,
        backend_name="claude",
        join_url=None,
        language=DEFAULT_LANGUAGE,
    )


async def test_worker_records_every_stop_phase_with_elapsed_ms(tmp_path, monkeypatch):
    """[AC-1] 停止の各段階（spine 終了 / 補助 task / 閉じ / 外側 backend 終了）が経過 ms 付きで残る（#2784）。"""
    from doggies.services.runlog import RunLog

    log: list[str] = []
    monkeypatch.setattr(
        "doggies.commands.shepherd.adapters.build_pre_meeting_backend",
        lambda *a, **k: _RecordingBackend("pre", log),
    )

    async def _pre_then_stop(runtime, events, stop, *, chat_inbound=None):
        await runtime._gateway._ensure_pre_backend()
        stop.set()

    monkeypatch.setattr(listen, "_run_chat_only_spine", _pre_then_stop)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen-worker") as runlog:
        await asyncio.wait_for(
            listen._listen_worker(_stop_config(tmp_path), abs_dir=tmp_path, telemetry=None, backend_name="claude"),
            timeout=10,
        )

    events = read_runlog_events(runlog.dir)
    phases = [e["payload"]["phase"] for e in events if e["event"] == "worker_stop_phase"]
    assert phases == ["spine_exited", "gateway_closed"]  # 外側の backend は #3185 で無くなった
    aux = {e["payload"]["task"]: e["payload"] for e in events if e["event"] == "worker_aux_task_done"}
    assert set(aux) == {"sink", "sentinel", "chat_tail"}
    assert all(p["outcome"] == "ok" and isinstance(p["elapsed_ms"], int) for p in aux.values())
    closes = {e["payload"]["which"] for e in events if e["event"] == "worker_backend_close"}
    assert closes == {"pre_meeting", "chat"}


async def test_worker_aux_task_outcomes_are_distinguished(tmp_path, monkeypatch):
    """[AC-1] 補助 task の結果は ok / timeout / cancelled / error を区別して残る（#2784）。"""
    from doggies.services.runlog import RunLog

    async def _hang():
        await asyncio.sleep(60)

    async def _boom():
        raise ValueError("x")

    async def _cancelled():
        raise asyncio.CancelledError

    monkeypatch.setattr("doggies.commands.shepherd.stop_log._LEAVE_GRACE", 0.05)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen-worker") as runlog:
        stage_log = WorkerStopLog([])
        for name, coro in (("hang", _hang()), ("boom", _boom()), ("cancel", _cancelled())):
            await stage_log.wait_aux(name, asyncio.ensure_future(coro))

    outcomes = {
        e["payload"]["task"]: e["payload"]["outcome"]
        for e in read_runlog_events(runlog.dir)
        if e["event"] == "worker_aux_task_done"
    }
    assert outcomes == {"hang": "timeout", "boom": "error", "cancel": "cancelled"}


# ---------------------------------------------------------------------------
# worker argv: 実 CLI 整合（DIR は位置引数。--dir は失敗）
# ---------------------------------------------------------------------------


def test_listen_worker_argv_uses_positional_dir():
    argv = listen._container_listen_worker_argv(session_ts="20260101-120000", backend_name="claude")
    assert argv[:3] == ["shepherd", "listen-worker", "/work"]
    assert "--dir" not in argv
    assert "--session-ts" in argv and "20260101-120000" in argv
    assert "--backend" in argv and "claude" in argv
    assert "--interval" not in argv  # 助言の間隔は #3185 で無くなった


def test_listen_worker_argv_parses_against_real_cli():
    """生成 argv が実 click CLI に通る。``--dir`` で叩くと "No such option" で失敗する（#913 S1a と同じ回帰固定）。"""
    from click.testing import CliRunner

    from doggies.cli import cli

    argv = listen._container_listen_worker_argv(session_ts="20260101-120000", backend_name="claude")
    # 実体（run_listen_worker）は呼ばせず、引数 parse だけを検証する。
    import doggies.commands.shepherd.listen as listen_mod

    runner_ = CliRunner()
    called = {}

    def _fake(dir, *, session_ts, backend_name, **kw):  # noqa: ANN001, ARG001
        called["dir"] = dir
        called["session_ts"] = session_ts
        return 0

    import unittest.mock as mock

    with mock.patch.object(listen_mod, "run_listen_worker", _fake):
        ok = runner_.invoke(cli, argv)
    assert ok.exit_code == 0, ok.output
    assert called["dir"] == "/work"
    assert called["session_ts"] == "20260101-120000"

    # --dir で叩くと失敗する（DIR は位置引数）
    bad = CliRunner().invoke(
        cli, ["shepherd", "listen-worker", "--dir", "/work", "--session-ts", "x", "--backend", "claude"]
    )
    assert bad.exit_code != 0
    assert "No such option" in bad.output


# ---------------------------------------------------------------------------
# host broker 結線: worker spawn + advice tail → broadcast + graceful stop
# ---------------------------------------------------------------------------


async def test_broker_spawns_chat_worker_tails_events_and_stops_gracefully(tmp_path, monkeypatch):
    """チャットの入口がある broker は ``--chat-only`` worker を正しい argv で spawn し、worker が書いた観測 event を
    TUI / wire へ流し、停止時に worker を graceful に畳む（astop → wait。enforcement 非依存）。実 confinement /
    実音声は使わない。"""
    import io

    config, session_dir = _quiet_chat_config(tmp_path)
    worker_events = listen._worker_events_path(session_dir)

    launched: dict = {}
    handle = FakeConfinedWorker()

    async def _fake_launch(argv, *, project_dir, name, backend_name, hydrate_globs, session_dir=None, enforcement=None):
        launched.update(argv=argv, name=name, session_dir=session_dir, enforcement=enforcement)
        # worker が pre-meeting を始めたことを観測 event として書いたのを模す
        LineAppender(worker_events).append_line('{"event":"spine_started","spine":"chat"}')
        return handle

    async def _fake_run_listen_session(runtime, *, events, stop, **kwargs):
        launched["host_session_kwargs"] = kwargs  # host は chat を回さない（入口は worker へ渡す）
        await asyncio.sleep(0.6)  # tail の poll 1 周期
        stop.set()
        return None

    monkeypatch.setattr(listen.confinement, "launch_confined", _fake_launch)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)  # 実 install はしない（#1565）
    monkeypatch.setattr(listen, "run_listen_session", _fake_run_listen_session)

    wire = io.StringIO()
    await listen._run_listen_broker(
        config,
        abs_dir=tmp_path,
        tui=_chat_tui_stub(),  # type: ignore[arg-type]
        mic=object(),
        system_src=None,
        transcript_store=_FileTranscriptStore(session_dir / "transcript.txt"),
        events=asyncio.Queue(),
        stop=asyncio.Event(),
        backend_name="claude",
        project_type="",
        wire_out=wire,
        chat_inbound=asyncio.Queue(),
    )

    # worker は位置引数 DIR + --session-ts + --chat-only で spawn される（--dir は使わない）
    assert launched["argv"][:3] == ["shepherd", "listen-worker", "/work"]
    assert "--dir" not in launched["argv"]
    assert "--chat-only" in launched["argv"]
    assert config.session_ts in launched["argv"]
    assert launched["name"].startswith("doggies-shepherd-chat-")
    assert launched["host_session_kwargs"] == {}  # host の session に chat の入口を渡さない
    # enforcement は明示指定しない（active_enforcement_name() の既定解決に任せる。#981）。
    assert launched["enforcement"] is None
    # session_dir は broker が計算済みの絶対パスをそのまま渡す（windows の停止センチネル用。#981 S5b）。
    assert launched["session_dir"] == session_dir
    records = _wire_records(wire)
    assert ("chat_available", {"available": True, "reason": ""}) in [(r["event"], r["payload"]) for r in records]
    assert ("spine_started", "chat") in {(r["event"], r["payload"].get("spine")) for r in records}
    # graceful stop: astop（停止シグナル/センチネル）→ wait（exit 見届け）の順
    assert handle.calls[:2] == ["astop", "wait"]
    assert "kill" not in handle.calls  # 1 回停止なら kill しない


async def test_broker_without_chat_surface_never_launches_worker(tmp_path, monkeypatch):
    """チャットの入口が無い起動（``--json`` だけ）は worker も LLM も起動せず、録音だけを回す（#992 / #3185）。"""
    import io

    config, session_dir = _quiet_chat_config(tmp_path)
    state: dict = {}

    async def _fail_launch(*_a, **_k):
        raise AssertionError("チャットの入口が無い起動で worker を launch してはならない")

    async def _fake_run_listen_session(runtime, *, events, stop, **kwargs):
        state["host_session_kwargs"] = kwargs
        return None

    monkeypatch.setattr(listen.confinement, "launch_confined", _fail_launch)
    monkeypatch.setattr(listen, "run_listen_session", _fake_run_listen_session)

    wire = io.StringIO()
    audio_failure = await listen._run_listen_broker(
        config,
        abs_dir=tmp_path,
        tui=_chat_tui_stub(),  # type: ignore[arg-type]
        mic=None,
        system_src=None,
        transcript_store=_FileTranscriptStore(session_dir / "transcript.txt"),
        events=asyncio.Queue(),
        stop=asyncio.Event(),
        backend_name="claude",
        project_type="",
        wire_out=wire,
        chat_inbound=None,
    )

    assert audio_failure is None  # #1267: 正常終了は None
    assert state["host_session_kwargs"] == {}
    assert not listen._worker_events_path(session_dir).exists()
    # 「静かに何も起きない」は pre-meeting の spine_skipped（reason=quiet）で wire に残す。助言の skip は出さない。
    skipped = [
        (r["payload"]["spine"], r["payload"]["reason"]) for r in _wire_records(wire) if r["event"] == "spine_skipped"
    ]
    assert skipped == [("pre_meeting", "quiet")]


# --------------------------------------------------------------------------- #
# #1565: confined worker を spawn する前に host が skills を install する / worker の
# exit code を親が観測する。
# --------------------------------------------------------------------------- #


async def _run_broker_with_worker(tmp_path, monkeypatch, *, worker, **broker_kwargs):
    """``launch_confined`` と ``install_user_skills`` を差し替えて broker を 1 往復させ、呼び出し順を返す。

    worker が起動するのはチャットの入口がある起動だけなので、既定でチャットの入口を渡す（#3185）。
    """
    config, session_dir = _quiet_chat_config(tmp_path)
    order: list[str] = []
    broker_kwargs.setdefault("chat_inbound", asyncio.Queue())

    async def _fake_launch(*_a, **_k):
        order.append("launch")
        return worker

    async def _fake_run_listen_session(runtime, *, events, stop, **_k):
        stop.set()
        return None

    monkeypatch.setattr(listen.confinement, "launch_confined", _fake_launch)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: order.append("install"))
    monkeypatch.setattr(listen, "run_listen_session", _fake_run_listen_session)

    await listen._run_listen_broker(
        config,
        abs_dir=tmp_path,
        tui=_chat_tui_stub(),  # type: ignore[arg-type]
        mic=None,
        system_src=None,
        transcript_store=_FileTranscriptStore(session_dir / "transcript.txt"),
        events=asyncio.Queue(),
        stop=asyncio.Event(),
        backend_name="claude",
        project_type="strategy",
        **broker_kwargs,
    )
    return order


async def test_broker_installs_skills_before_spawning_chat_worker(tmp_path, monkeypatch):
    """[AC-6] チャットを使わない会議でも、confined worker を spawn する前に host が install する（#1565）。

    実機で踏んだ経路: 以前は TUI 経路の install を通らず、旧 lazy 経路もバックヤードチャットを実際に使うまで
    走らないため、host 側 install が一度も走らないまま confined worker に到達していた。
    """
    order = await _run_broker_with_worker(
        tmp_path,
        monkeypatch,
        worker=FakeConfinedWorker(),
        chat_inbound=asyncio.Queue(),  # チャットの入口はあるが質問は打たない
    )
    assert order == ["install", "launch"]


async def test_broker_records_worker_exit_code_in_parent_runlog(tmp_path, monkeypatch):
    """[AC-10][AC-11] worker が非 0 で終わったら、親の events に exit code が残り summary が
    ``completed`` だけを名乗らない（#1565）。"""
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await _run_broker_with_worker(tmp_path, monkeypatch, worker=FakeConfinedWorker(exit_code=1))

    exited = [e for e in read_runlog_events(runlog.dir) if e["event"] == "worker_exited"]
    assert len(exited) == 1
    assert exited[0]["payload"]["exit_code"] == 1
    # 停止送出の直前に記録され、録音保存からの空白を切り分けられる（#2784）。
    assert any(e["event"] == "worker_teardown_started" for e in read_runlog_events(runlog.dir))
    assert exited[0]["level"] == "error"
    assert json.loads(runlog.summary_path.read_text(encoding="utf-8"))["worker_exit_code"] == 1


def test_confined_listen_worker_survives_orphaned_manifest(tmp_path, monkeypatch, confined_home_with_orphan):
    """[AC-2] confined 子として起動した listen-worker が、user scope に orphan を抱えた状態でも
    ``listen_worker_start`` の次まで到達する（events.jsonl が 1 行で終わらない）。

    #1565 の再現条件そのもの: orphan があると ``_install_skills`` が manifest を書きに行き、
    seatbelt の write-deny で ``PermissionError`` → ``*_start`` 1 行だけ残して即死していた。
    """
    from doggies.services.runlog import current_runlog

    project = tmp_path / "project"
    (project / ".doggies/sessions/20260101-120000").mkdir(parents=True)

    project_logs(project).mkdir(parents=True)  # 本番の host が子の起動前に用意する領域

    async def _fake_worker(*_a, **_k):
        runlog = current_runlog()
        assert runlog is not None
        runlog.event_sync("listen_worker_probe", stage="listen")

    monkeypatch.setattr(listen, "_listen_worker", _fake_worker)

    rc = listen.run_listen_worker(str(project), session_ts="20260101-120000")

    assert rc == 0
    runlog_dir = next((project_logs(project) / "shepherd").iterdir())
    events = [e["event"] for e in read_runlog_events(runlog_dir)]
    assert events == ["listen_worker_start", "listen_worker_probe"]  # 1 行で終わらない


async def test_broker_graceful_worker_exit_leaves_no_warning_field(tmp_path, monkeypatch):
    """graceful stop（exit 0）では警告フィールドを立てない（2 回目 Ctrl+C の kill 昇格と混ぜない）。"""
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await _run_broker_with_worker(tmp_path, monkeypatch, worker=FakeConfinedWorker())

    exited = [e for e in read_runlog_events(runlog.dir) if e["event"] == "worker_exited"]
    assert exited[0]["payload"]["exit_code"] == 0
    assert exited[0]["level"] == "info"
    assert "worker_exit_code" not in json.loads(runlog.summary_path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# #1453: worker の launch 失敗を録音（deliverable spine）に巻き込まず degrade させる。
# 「録音 = deliverable、chat = nicety」の優先。
# --------------------------------------------------------------------------- #


class _RecordingTui:
    """``append_status`` とチャット echo を記録するだけの TUI ダブル（degrade 行の検証用）。"""

    def __init__(self) -> None:
        self.statuses: list[str] = []
        self.questions: list[str] = []

    def append_status(self, text: str, *_a, **_k) -> None:
        self.statuses.append(text)

    def add_chat_question(self, question: str, *_a, **_k) -> None:
        self.questions.append(question)

    def add_chat_reply(self, *_a, **_k) -> None:
        pass


async def _run_broker_with_failing_launch(
    tmp_path,
    monkeypatch,
    *,
    error: Exception,
    tui,
    wire_out=None,
    run_session=None,
    **broker_kwargs,
):
    """``launch_confined`` を失敗させて broker を 1 往復させ、``(audio_failure, seen, session_dir)`` を返す。"""
    config, session_dir = _quiet_chat_config(tmp_path)
    seen: dict = {}
    broker_kwargs.setdefault("chat_inbound", asyncio.Queue())

    async def _boom(*_a, **_k):
        raise error

    async def _fake_run_listen_session(runtime, *, events, stop, **_k):
        seen["host_session_ran"] = True
        if run_session is not None:
            await run_session()
        stop.set()
        return None

    monkeypatch.setattr(listen.confinement, "launch_confined", _boom)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)  # 実 install はしない（#1565）
    monkeypatch.setattr(listen, "run_listen_session", _fake_run_listen_session)

    audio_failure = await listen._run_listen_broker(
        config,
        abs_dir=tmp_path,
        tui=tui,  # type: ignore[arg-type]
        mic=None,
        system_src=None,
        transcript_store=_FileTranscriptStore(session_dir / "transcript.txt"),
        events=asyncio.Queue(),
        stop=asyncio.Event(),
        backend_name="claude",
        project_type="",
        wire_out=wire_out,
        **broker_kwargs,
    )
    return audio_failure, seen, session_dir


def _wire_records(wire_out) -> list[dict]:
    return [json.loads(line) for line in wire_out.getvalue().splitlines() if line.strip()]


async def test_broker_degrades_when_chat_worker_launch_fails(tmp_path, monkeypatch):
    """[AC-1][AC-2][AC-5] chat worker の launch 失敗は例外を投げず、録音 spine を走り切る。 # [LOGIC]

    従来はここで ``ClickException`` を re-raise していたため、win32 の enforcement が launch を
    持たない（#1909 G1）だけで**会議の録音も議事録も 1 文字も残らなかった**。
    """
    import click

    tui = _RecordingTui()
    audio_failure, seen, _ = await _run_broker_with_failing_launch(
        tmp_path,
        monkeypatch,
        error=click.ClickException("enforcement 'windows-tool-gate' は persistent worker（listen）を未サポートです。"),
        tui=tui,
    )

    assert audio_failure is None  # 例外を伝播せず、正常終了（#1267 の戻り値契約）
    assert seen["host_session_ran"] is True  # deliverable spine（transcript）は従来どおり回った
    degrade = [s for s in tui.statuses if "録音と議事録は継続します" in s]
    assert len(degrade) == 1  # AC-5: 継続する事実まで TUI に出す
    assert "未サポート" in degrade[0]  # 原因（enforcement の message）まで見せる
    # 「応答が返らない」ことまで言う（黙って無反応にしない）
    assert any("応答は返りません" in s for s in tui.statuses)


async def test_broker_degrades_on_any_exception(tmp_path, monkeypatch):
    """[AC-2] ClickException 以外（docker daemon 不調など任意の例外）でも同じ規律で degrade する。 # [LOGIC]"""
    tui = _RecordingTui()
    audio_failure, seen, _ = await _run_broker_with_failing_launch(
        tmp_path,
        monkeypatch,
        error=RuntimeError("docker daemon に接続できません"),
        tui=tui,
    )

    assert audio_failure is None
    assert seen["host_session_ran"] is True
    assert any("録音と議事録は継続します" in s for s in tui.statuses)


async def test_broker_launch_failure_emits_degraded_wire_events(tmp_path, monkeypatch):
    """[AC-3] wire に ``spine_failed``（degraded）と、走らなくなった spine の ``spine_skipped`` が出る。 # [LOGIC]

    ``spine_skipped`` があることで「静かに何も起きない」と「壊れて何も起きない」を機械判定できる（#1909 ②）。
    失敗は ``chat`` spine として記録する（会議中の助言は #3185 で無くなった）。
    """
    import io

    wire = io.StringIO()
    await _run_broker_with_failing_launch(
        tmp_path,
        monkeypatch,
        error=RuntimeError("bwrap not found"),
        tui=_RecordingTui(),
        wire_out=wire,
    )

    records = _wire_records(wire)
    failed = [r for r in records if r["event"] == "spine_failed"]
    assert len(failed) == 1
    payload = failed[0]["payload"]
    assert payload["stage"] == "worker_launch"  # scripts/win_probe.py が読む鍵
    assert payload["spine"] == "chat"
    assert payload["degraded"] is True  # 「観測したが死んだ」と区別する
    assert payload["error"] == "bwrap not found"
    assert payload["enforcement"]
    skipped = {(r["payload"]["spine"], r["payload"]["reason"]) for r in records if r["event"] == "spine_skipped"}
    assert skipped == {("chat", "worker_launch_failed"), ("pre_meeting", "worker_launch_failed")}


async def test_broker_launch_failure_marks_runlog_summary_degraded(tmp_path, monkeypatch):
    """[AC-4] RunLog に失敗イベントが残り、summary が ``completed`` だけを名乗らない。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await _run_broker_with_failing_launch(
            tmp_path, monkeypatch, error=RuntimeError("bwrap not found"), tui=_RecordingTui()
        )

    events = read_runlog_events(runlog.dir)
    failed = [e for e in events if e["event"] == "listen_worker_launch_failed"]
    assert len(failed) == 1
    assert failed[0]["level"] == "error"
    assert failed[0]["payload"]["error"] == "bwrap not found"
    assert failed[0]["payload"]["degraded"] is True
    # worker は 1 度も上がっていないので launched / exited は記録されない
    assert not [e for e in events if e["event"] in {"chat_worker_launched", "worker_exited"}]
    assert json.loads(runlog.summary_path.read_text(encoding="utf-8"))["worker_launch_degraded"] is True


async def test_broker_degrade_keeps_chat_echo_and_cleans_ipc(tmp_path, monkeypatch):
    """[AC-6] degrade 経路でも host 側のチャット echo は生き、teardown は例外なく IPC を掃除する。 # [LOGIC]

    worker が居ないので応答は返らないが、echo（host の仕事）まで止めると打った質問が TUI から
    消える。``container is None`` でも tail タスクは畳まれ、chat の IPC ファイルは削除される。
    """
    inbound: asyncio.Queue[str] = asyncio.Queue()
    tui = _RecordingTui()

    async def _ask_and_wait() -> None:
        await inbound.put("いまの論点は？")
        for _ in range(60):
            if tui.questions:
                return
            await asyncio.sleep(0.05)

    audio_failure, _, session_dir = await _run_broker_with_failing_launch(
        tmp_path,
        monkeypatch,
        error=RuntimeError("boom"),
        tui=tui,
        chat_inbound=inbound,
        run_session=_ask_and_wait,
    )

    assert audio_failure is None
    assert tui.questions == ["いまの論点は？"]  # host 側 echo は生きている
    assert not listen._chat_jsonl_path(session_dir).exists()  # teardown が IPC を掃除した


# #929: 音声を一度も取れず terminal 失敗した run は summary.status を "completed" にせず
# "failed" にし、exit も非0 で失敗を外形化する（silent death の解消）。
# --------------------------------------------------------------------------- #
def test_run_listen_flushes_failed_and_exits_when_audio_never_ran(tmp_path, monkeypatch):
    """``_listen`` がエラーメッセージ（音源が terminal に準備不能）を返すと
    summary.status="failed" + exit 非0（#929）で、その**真因が summary.json の error まで届く**
    （#1267 AC-1/AC-2 の主証跡: events.jsonl を遡らなくても summary.json だけで真因が分かる）。
    """

    async def _fake_listen(*_a, **_k):
        return "STT engine died: ConnectionResetError: Connection lost (stderr: No GeneralASR asset for language ja)"

    monkeypatch.setattr(listen, "_listen", _fake_listen)

    with pytest.raises(SystemExit) as ei:
        listen.run_listen(str(tmp_path))
    assert ei.value.code == 1

    summaries = list((project_logs(tmp_path) / "shepherd").glob("*/summary.json"))
    assert summaries, "summary.json が書かれていない"
    data = json.loads(summaries[0].read_text(encoding="utf-8"))
    assert data["status"] == "failed"  # ← 従来は "completed" に化けていた（#929）
    # #1267 AC-1/AC-2: events.jsonl を遡らなくても summary.json の error だけで
    # 「日本語音声認識アセットが未導入」と分かる。
    assert "No GeneralASR asset for language ja" in data["error"]


def test_run_listen_flushes_completed_when_audio_ran(tmp_path, monkeypatch):
    """``_listen`` が None（音声が走り正常終了）を返すと従来どおり summary.status="completed"（#929 回帰防止）。"""

    async def _fake_listen(*_a, **_k):
        return None

    monkeypatch.setattr(listen, "_listen", _fake_listen)

    listen.run_listen(str(tmp_path))  # SystemExit は上がらない

    summaries = list((project_logs(tmp_path) / "shepherd").glob("*/summary.json"))
    assert summaries, "summary.json が書かれていない"
    data = json.loads(summaries[0].read_text(encoding="utf-8"))
    assert data["status"] == "completed"


# ---------------------------------------------------------------------------
# #1352 seam 拡張: 観測 event の (de)serialize round-trip + tail のルーティング
# ---------------------------------------------------------------------------


def test_event_line_roundtrip_thinking():
    from doggies.commands.shepherd.listen_ipc import event_to_json_line
    from doggies.domain.shepherd.events import Thinking

    line = event_to_json_line(Thinking())
    assert line is not None
    assert isinstance(event_from_json_line(line), Thinking)


def test_event_line_roundtrip_pre_meeting_with_context():
    from doggies.commands.shepherd.listen_ipc import event_to_json_line
    from doggies.domain.shepherd.events import PreMeetingLoaded
    from doggies.domain.shepherd.types import AgendaPosition, PreMeetingContext, PreMeetingResult

    result = PreMeetingResult(
        context=PreMeetingContext(
            root_question="Q?",
            day_one_hypothesis=["H1", "H2"],
            recent_decisions=["d"],
            suggested_agenda=["A?"],
            position_to_agenda=[AgendaPosition(position="P", reasons=["r1", "r2"])],
        )
    )
    line = event_to_json_line(PreMeetingLoaded(result=result))
    assert line is not None
    restored = event_from_json_line(line)
    assert isinstance(restored, PreMeetingLoaded)
    assert restored.result == result


def test_event_line_roundtrip_pre_meeting_invalid_response():
    from doggies.commands.shepherd.listen_ipc import event_to_json_line
    from doggies.domain.shepherd.events import PreMeetingLoaded
    from doggies.domain.shepherd.types import PreMeetingResult

    result = PreMeetingResult(context=None, invalid_response="raw text")
    line = event_to_json_line(PreMeetingLoaded(result=result))
    assert line is not None
    restored = event_from_json_line(line)
    assert isinstance(restored, PreMeetingLoaded)
    assert restored.result.context is None
    assert restored.result.invalid_response == "raw text"


def test_line_without_event_key_is_rejected():
    """``"event"`` キーの無い行（#3185 より前の助言行）は壊れた行として ``ValueError``（呼び出し側が skip）。"""

    with pytest.raises(ValueError):
        event_from_json_line('{"step_number":3,"step_name":"s","advice":{"kind":"keep_standby","reason":"on_track"}}')


def test_event_to_json_line_returns_none_for_untracked_event():
    from doggies.commands.shepherd.listen_ipc import event_to_json_line
    from doggies.domain.shepherd.events import Info

    assert event_to_json_line(Info(message="x")) is None


async def test_tail_routes_observation_events_to_tui_and_wire(tmp_path):
    """AC-10: worker-events.jsonl の観測 event は TUI と wire に合流する（Slack / 会議チャットへは出さない。#3185）。"""
    import io

    from doggies.commands.shepherd.listen_ipc import event_to_json_line
    from doggies.domain.shepherd.events import PreMeetingLoaded, SpineStarted, Thinking
    from doggies.domain.shepherd.types import PreMeetingResult
    from doggies.tui.shepherd.listen import ListenTUI

    session_dir = tmp_path / "sess"
    session_dir.mkdir()
    path = listen._worker_events_path(session_dir)
    appender = LineAppender(path)
    for event in (
        Thinking(),
        PreMeetingLoaded(result=PreMeetingResult(context=None, invalid_response="raw")),
        SpineStarted(spine="chat"),
    ):
        line = event_to_json_line(event)
        assert line is not None
        appender.append_line(line)

    tui = ListenTUI(project_name="p", session_ts="ts")
    wire = io.StringIO()
    stop = asyncio.Event()
    stop.set()
    await listen._tail_worker_events(OffsetTailReader(path), stop, wire_out=wire, tui=tui)

    assert tui._pre_meeting_loaded is True  # PreMeetingLoaded → context ペイン
    names = [r["event"] for r in _wire_records(wire)]
    assert names == ["status_changed", "pre_meeting_loaded", "spine_started"]


# ---------------------------------------------------------------------------
# #1353 私密性: ChatMessage / ChatReply は wire / seam へ流れない
# ---------------------------------------------------------------------------


def test_chat_events_reach_private_desktop_wire():
    """#2005: private Desktop wire へ質問と応答を送る（egress は別経路）。"""
    import io

    from doggies.commands.shepherd.event_handlers import emit_wire_event
    from doggies.domain.shepherd.events import ChatMessage, ChatReply

    out = io.StringIO()
    emit_wire_event(ChatMessage(text="q"), out)
    emit_wire_event(ChatReply(text="a"), out)
    assert [json.loads(line)["event"] for line in out.getvalue().splitlines()] == ["chat_message", "chat_reply"]


def test_chat_events_do_not_reach_seam():
    """AC-6: バックヤードチャットは worker→host seam（worker-events.jsonl）にも書かれない。"""
    from doggies.commands.shepherd.listen_ipc import event_to_json_line
    from doggies.domain.shepherd.events import ChatMessage, ChatReply

    assert event_to_json_line(ChatMessage(text="q")) is None
    assert event_to_json_line(ChatReply(text="a")) is None


# ---------------------------------------------------------------------------
# #1356 broker バックヤードチャット: 専用 IPC（chat.jsonl / chat-reply.jsonl）
# ---------------------------------------------------------------------------


def test_chat_question_line_roundtrip():
    from doggies.commands.shepherd.listen_ipc import chat_question_from_json_line, chat_question_to_json_line

    line = chat_question_to_json_line("この数字の根拠は？")
    assert "\n" not in line
    assert chat_question_from_json_line(line) == "この数字の根拠は？"
    with pytest.raises(ValueError):
        chat_question_from_json_line("garbage")


def test_chat_reply_line_roundtrip():
    from doggies.commands.shepherd.listen_ipc import chat_reply_from_json_line, chat_reply_to_json_line

    line = chat_reply_to_json_line("7/21 議事録の\n決定事項です")
    assert chat_reply_from_json_line(line) == "7/21 議事録の\n決定事項です"
    with pytest.raises(ValueError):
        chat_reply_from_json_line('{"nope": 1}')


async def test_sink_routes_chat_reply_to_dedicated_file(tmp_path):
    """AC-3: ChatReply は chat-reply.jsonl へ、観測 event の seam（worker-events.jsonl）には載らない。

    ChatMessage は捨てる。
    """
    from doggies.commands.shepherd.listen_ipc import chat_reply_from_json_line
    from doggies.domain.shepherd.events import ChatMessage, ChatReply

    advice_path = tmp_path / "worker-events.jsonl"
    reply_path = tmp_path / "chat-reply.jsonl"
    events: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()

    await events.put(ChatMessage(text="質問"))
    await events.put(ChatReply(text="応答です"))

    task = asyncio.create_task(
        listen._sink_worker_events(
            events, LineAppender(advice_path), stop, chat_reply_appender=LineAppender(reply_path)
        )
    )
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=1.0)

    reply_lines = reply_path.read_text(encoding="utf-8").splitlines()
    assert [chat_reply_from_json_line(line) for line in reply_lines] == ["応答です"]
    # chat は観測 event の seam（worker-events.jsonl）に混入しない（そもそも何も書かれない）
    assert not advice_path.exists() or not advice_path.read_text(encoding="utf-8")


async def test_worker_chat_tail_feeds_inbound_queue(tmp_path):
    """AC-1: host が chat.jsonl に書いた質問を worker tail が 1 回ずつ queue へ流す。"""
    from doggies.commands.shepherd.listen_ipc import chat_question_to_json_line

    chat_path = tmp_path / "chat.jsonl"
    appender = LineAppender(chat_path)
    inbound: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    task = asyncio.create_task(
        listen._tail_chat_questions_into_queue(OffsetTailReader(chat_path), inbound, stop, poll_s=0.01)
    )
    appender.append_line(chat_question_to_json_line("Q1"))
    appender.append_line("broken-line")
    appender.append_line(chat_question_to_json_line("Q2"))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=1.0)
    got = [inbound.get_nowait() for _ in range(inbound.qsize())]
    assert got == ["Q1", "Q2"]  # 壊れた行は skip


async def test_host_pump_echoes_and_writes_question(tmp_path):
    """AC-4: host ポンプは ``[CHAT] >`` を即時 echo し、chat.jsonl へ 1 行 JSON で書く（意思決定 #2）。"""
    from doggies.commands.shepherd.listen_ipc import chat_question_from_json_line
    from doggies.tui.shepherd.listen import ListenTUI

    chat_path = tmp_path / "chat.jsonl"
    tui = ListenTUI(project_name="p", session_ts="ts")
    inbound: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    task = asyncio.create_task(listen._pump_chat_questions_to_worker(inbound, LineAppender(chat_path), tui, stop))
    await inbound.put("今の論点を整理して")
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=1.0)

    activity = " ".join(str(line) for line in tui._activity_lines)
    assert "[CHAT] >" in activity and "今の論点を整理して" in activity  # worker 往復なしで echo 済み
    lines = chat_path.read_text(encoding="utf-8").splitlines()
    assert [chat_question_from_json_line(line) for line in lines] == ["今の論点を整理して"]


async def test_host_reply_tail_feeds_tui_only(tmp_path):
    """AC-3: chat-reply.jsonl の応答は TUI の activity 履歴にのみ流れる（stop 後の拾い切り込み）。"""
    from doggies.commands.shepherd.listen_ipc import chat_reply_to_json_line
    from doggies.tui.shepherd.listen import ListenTUI

    reply_path = tmp_path / "chat-reply.jsonl"
    appender = LineAppender(reply_path)
    tui = ListenTUI(project_name="p", session_ts="ts")
    stop = asyncio.Event()
    appender.append_line(chat_reply_to_json_line("応答A"))
    stop.set()  # 停止済みでも末尾を一度拾い切る
    await listen._tail_chat_replies_to_tui(OffsetTailReader(reply_path), tui, stop)
    activity = " ".join(str(line) for line in tui._activity_lines)
    assert "[CHAT] <" in activity and "応答A" in activity


def test_cleanup_chat_files_removes_only_chat_ipc(tmp_path):
    """AC-7: teardown は chat 系のみ削除し、transcript.txt / worker-events.jsonl は残す（意思決定 #1）。"""
    (tmp_path / "transcript.txt").write_text("t", encoding="utf-8")
    (tmp_path / "worker-events.jsonl").write_text("a", encoding="utf-8")
    listen._chat_jsonl_path(tmp_path).write_text("q", encoding="utf-8")
    listen._chat_reply_jsonl_path(tmp_path).write_text("r", encoding="utf-8")

    listen._cleanup_chat_files(tmp_path)

    assert not listen._chat_jsonl_path(tmp_path).exists()
    assert not listen._chat_reply_jsonl_path(tmp_path).exists()
    assert (tmp_path / "transcript.txt").exists()
    assert (tmp_path / "worker-events.jsonl").exists()
    listen._cleanup_chat_files(tmp_path)  # 冪等（存在しなくてもエラーにならない）


# ---------------------------------------------------------------------------
# #1357 / #3185: worker は常に chat-only（会議中の助言は無い）
# ---------------------------------------------------------------------------


def test_listen_worker_argv_always_has_chat_only():
    """host が作る argv には常に ``--chat-only`` が付き、実 click CLI に通る。"""
    from click.testing import CliRunner

    import doggies.commands.shepherd.listen as listen_mod
    from doggies.cli import cli

    argv = listen._container_listen_worker_argv(session_ts="20260101-120000", backend_name="claude")
    assert "--chat-only" in argv

    called: dict = {}

    def _fake(dir, *, session_ts, **kw):  # noqa: ANN001, ARG001
        called["session_ts"] = session_ts
        return 0

    import unittest.mock as mock

    with mock.patch.object(listen_mod, "run_listen_worker", _fake):
        ok = CliRunner().invoke(cli, argv)
    assert ok.exit_code == 0, ok.output
    assert called["session_ts"] == "20260101-120000"


def test_listen_worker_without_chat_only_is_rejected():
    """``--chat-only`` 無し（会議中の助言を回していた頃の呼び方）は UsageError で断る（#3185）。"""
    from click.testing import CliRunner

    import doggies.commands.shepherd.listen as listen_mod
    from doggies.cli import cli

    import unittest.mock as mock

    def _never(*_a, **_k):
        raise AssertionError("--chat-only 無しで worker を起動してはならない")

    with mock.patch.object(listen_mod, "run_listen_worker", _never):
        result = CliRunner().invoke(cli, ["shepherd", "listen-worker", "/work", "--session-ts", "x"])
    assert result.exit_code == 2
    assert "--chat-only" in result.output


def _quiet_chat_config(tmp_path):
    from doggies.domain.shepherd.types import ListenSessionConfig

    session_ts = "20260101-120000"
    session_dir = tmp_path / ".doggies/sessions" / session_ts
    session_dir.mkdir(parents=True)
    config = ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts=session_ts,
        agent="shepherd",
        backend_name="claude",
        join_url=None,
    )
    return config, session_dir


def _chat_tui_stub():
    return type(
        "T",
        (),
        {
            "append_status": lambda self, *a, **k: None,
            "add_chat_question": lambda self, *a, **k: None,
            "add_chat_reply": lambda self, *a, **k: None,
        },
    )()


async def test_broker_launches_chat_only_worker_without_question(tmp_path, monkeypatch):
    """#1441: チャットの入口があれば、質問ゼロでも ``--chat-only`` worker を起動する。

    worker 内の chat-only spine が冒頭で pre-meeting を回すので Context ペインが埋まる。
    """
    config, session_dir = _quiet_chat_config(tmp_path)
    launched: dict = {}
    handle = FakeConfinedWorker()

    async def _fake_launch(argv, *, project_dir, name, backend_name, hydrate_globs, session_dir=None, enforcement=None):
        launched["argv"] = argv
        launched["session_dir"] = session_dir
        return handle

    async def _fake_run_listen_session(runtime, *, events, stop, **kwargs):
        launched["host_session_kwargs"] = kwargs
        await stop.wait()  # 外部（テスト）が stop を立てるまで deliverable spine が生きている想定
        return None

    monkeypatch.setattr(listen.confinement, "launch_confined", _fake_launch)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)  # 実 install はしない（#1565）
    monkeypatch.setattr(listen, "run_listen_session", _fake_run_listen_session)

    inbound: asyncio.Queue[str] = asyncio.Queue()
    stop = asyncio.Event()
    task = asyncio.create_task(
        listen._run_listen_broker(
            config,
            abs_dir=tmp_path,
            tui=_chat_tui_stub(),  # type: ignore[arg-type]
            mic=None,
            system_src=None,
            transcript_store=_FileTranscriptStore(session_dir / "transcript.txt"),
            events=asyncio.Queue(),
            stop=stop,
            backend_name="claude",
            project_type="",
            wire_out=None,
            chat_inbound=inbound,
        )
    )
    await asyncio.sleep(0.05)
    assert launched["argv"][:3] == ["shepherd", "listen-worker", "/work"]
    assert "--chat-only" in launched["argv"]  # 質問を待たずに chat-only worker が起動している
    assert launched["host_session_kwargs"] == {}  # host は chat spine を回さない（worker が回す）
    assert launched["session_dir"] == session_dir

    await inbound.put("いまの論点は？")
    await asyncio.sleep(0.1)
    # 質問は host が chat.jsonl へ書く（#1356 意思決定 #2）
    assert listen._chat_jsonl_path(session_dir).exists()

    stop.set()
    await asyncio.wait_for(task, timeout=2.0)
    # graceful stop: astop → wait の順（kill 昇格なし）
    assert handle.calls[:2] == ["astop", "wait"]
    assert "kill" not in handle.calls
    # teardown で chat IPC ファイルは掃除される（#1356 意思決定 #1）
    assert not listen._chat_jsonl_path(session_dir).exists()


async def test_chat_only_worker_spine_answers_via_dedicated_files(tmp_path):
    """AC-2 統合: chat.jsonl の質問 → worker の chat-only spine（LLM mock）→ chat-reply.jsonl。

    worker-events.jsonl には観測 event（``"event"`` キー付き）だけが載り、チャットの本文は混ざらない。
    """
    from doggies.commands.shepherd.listen_ipc import (
        chat_question_to_json_line,
        chat_reply_from_json_line,
    )
    from doggies.domain.shepherd.session import _run_chat_only_spine

    session_dir = tmp_path
    (session_dir / "transcript.txt").write_text("", encoding="utf-8")
    advice_path = listen._worker_events_path(session_dir)
    reply_path = listen._chat_reply_jsonl_path(session_dir)

    runtime = _WorkerFakeRuntime()
    events: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    chat_inbound: asyncio.Queue = asyncio.Queue()

    chat_appender = LineAppender(listen._chat_jsonl_path(session_dir))
    chat_tail = asyncio.create_task(
        listen._tail_chat_questions_into_queue(
            OffsetTailReader(listen._chat_jsonl_path(session_dir)), chat_inbound, stop, poll_s=0.01
        )
    )
    sink = asyncio.create_task(
        listen._sink_worker_events(
            events, LineAppender(advice_path), stop, chat_reply_appender=LineAppender(reply_path)
        )
    )
    spine = asyncio.create_task(_run_chat_only_spine(runtime, events, stop, chat_inbound=chat_inbound))  # type: ignore[arg-type]

    await asyncio.sleep(0.05)
    chat_appender.append_line(chat_question_to_json_line("横から質問"))
    await asyncio.sleep(0.25)
    stop.set()
    for t in (spine, chat_tail, sink):
        await asyncio.wait_for(t, timeout=2.0)

    reply_lines = reply_path.read_text(encoding="utf-8").splitlines()
    assert any("応答: 横から質問" in chat_reply_from_json_line(line) for line in reply_lines)
    assert runtime.chat_questions == ["横から質問"]
    lines = advice_path.read_text(encoding="utf-8").splitlines()
    assert all(json.loads(line).get("event") for line in lines)  # 観測 event だけ（助言の行は無い）
    assert [type(event_from_json_line(line)).__name__ for line in lines][:2] == ["SpineStarted", "SpineStarted"]
    assert "横から質問" not in advice_path.read_text(encoding="utf-8")


def test_event_line_roundtrip_model_resolved():
    """#409: confined 経路でも実モデル名が host へ渡る（wire し忘れると無言で「既定」のまま残る）。"""
    from doggies.commands.shepherd.listen_ipc import event_to_json_line
    from doggies.domain.shepherd.events import ModelResolved

    line = event_to_json_line(ModelResolved(phase="pre", model="claude-sonnet-5"))
    assert line is not None
    restored = event_from_json_line(line)
    assert restored == ModelResolved(phase="pre", model="claude-sonnet-5")


def test_listen_worker_argv_propagates_agent():
    """host の --agent が worker へ伝わる。"""
    argv = listen._container_listen_worker_argv(
        session_ts="20260101-120000",
        backend_name="claude",
        agent="shepherd",
    )
    assert argv[argv.index("--agent") + 1] == "shepherd"


def test_listen_worker_argv_with_agent_parses_against_real_cli(monkeypatch):
    """--agent 付きの argv が実 click CLI に通り、run_listen_worker へ届く。"""
    from click.testing import CliRunner

    import doggies.commands.shepherd.listen as listen_mod
    from doggies.cli import cli

    argv = listen._container_listen_worker_argv(session_ts="20260101-120000", backend_name="claude", agent="shepherd")
    called: dict = {}

    def _fake(dir, **kwargs):  # noqa: ANN001, ARG001
        called.update(kwargs)
        return 0

    monkeypatch.setattr(listen_mod, "run_listen_worker", _fake)
    result = CliRunner().invoke(cli, argv, catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert called["agent"] == "shepherd"


# ---------------------------------------------------------------------------
# #1438: seam / wire の語彙拡張（broker 化で失われる観測点の回復）
# ---------------------------------------------------------------------------


# --------------------------------------------------------------------------- #
# #1966: worker の LLM 費用を host の summary.json / 失敗文言へ集計する
# --------------------------------------------------------------------------- #
def test_read_worker_cost_matches_session_ts_and_sums_turns(tmp_path):
    """[AC-4] session_ts が一致する worker run だけを読み、per-turn の ``cost_usd`` を合算する。 # [LOGIC]"""
    run_id = write_worker_runlog(tmp_path, "20260906-130549", [0.5, 0.028])
    # 別セッションの worker run は数えない（同じ logs dir に並ぶ）。
    other = project_logs(tmp_path) / "shepherd/29991231-235959-listen-worker"
    other.mkdir(parents=True)
    (other / "events.jsonl").write_text(
        json.dumps({"event": "listen_worker_start", "payload": {"session_ts": "other"}})
        + "\n"
        + json.dumps({"event": "turn_metrics", "payload": {"cost_usd": 9.0}})
        + "\n"
    )

    cost = listen._read_worker_cost(tmp_path, "20260906-130549")

    assert cost == listen.WorkerCost(run_id=run_id, cost_usd=0.528, turn_count=2)
    assert listen._read_worker_cost(tmp_path, "unknown-session") is None


def test_worker_cost_survives_forced_exit(tmp_path):
    """強制終了で summary を閉じられなくても、端末に書いた行だけから費用を集計する。"""
    code = """
import os
from pathlib import Path
from doggies.services.runlog import RunLog

with RunLog(cwd=Path.cwd(), dog="shepherd", run_kind="listen-worker") as log:
    log.event_sync("listen_worker_start", session_ts="20260906-130549")
    log.event_sync("turn_metrics", cost_usd=0.528)
    print(log.run_id, flush=True)
    os._exit(7)
"""
    child = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert child.returncode == 7, child.stderr
    assert listen._read_worker_cost(tmp_path, "20260906-130549") == listen.WorkerCost(
        run_id=child.stdout.strip(), cost_usd=0.528, turn_count=1
    )
    assert not (tmp_path / ".doggies/logs").exists()


async def _run_broker_with_worker_cost(
    tmp_path, monkeypatch, *, audio_failure: str | None, costs: list[float | None] | None
):
    """worker が RunLog に費用を残して exit する broker 1 往復を host RunLog 内で回す。"""
    from doggies.domain.shepherd.types import ListenSessionConfig
    from doggies.services.runlog import RunLog

    session_ts = "20260906-130549"
    session_dir = tmp_path / ".doggies/sessions" / session_ts
    session_dir.mkdir(parents=True)
    config = ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts=session_ts,
        agent="shepherd",
        backend_name="claude",
        join_url="https://teams.microsoft.com/l/meetup-join/x",
    )

    async def _fake_launch(*_a, **_k):
        if costs is not None:
            write_worker_runlog(tmp_path, session_ts, costs)
        return FakeConfinedWorker()

    async def _fake_run_listen_session(runtime, *, events, stop, **_k):
        stop.set()
        return audio_failure

    monkeypatch.setattr(listen.confinement, "launch_confined", _fake_launch)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "run_listen_session", _fake_run_listen_session)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as host_log:
        result = await listen._run_listen_broker(
            config,
            abs_dir=tmp_path,
            tui=_RecordingTui(),  # type: ignore[arg-type]
            mic=None,
            system_src=None,
            transcript_store=_FileTranscriptStore(session_dir / "transcript.txt"),
            events=asyncio.Queue(),
            stop=asyncio.Event(),
            backend_name="claude",
            project_type="",
            chat_inbound=asyncio.Queue(),
        )
    return result, read_runlog_events(host_log.dir), json.loads(host_log.summary_path.read_text(encoding="utf-8"))


async def test_broker_join_failure_carries_worker_cost_to_host_summary(tmp_path, monkeypatch):
    """[AC-4] 入室失敗 run でも worker の費用が host summary に載り、失敗文言にも添えられる。 # [LOGIC]"""
    result, events, summary = await _run_broker_with_worker_cost(
        tmp_path, monkeypatch, audio_failure="ホストに参加を拒否されました", costs=[0.528]
    )

    assert result == "ホストに参加を拒否されました（worker の LLM 費用 $0.53 / 1 turn が発生済み）"
    assert summary["worker_cost_usd"] == 0.528
    assert summary["worker_turn_count"] == 1
    assert summary["worker_run_id"].endswith("-listen-worker")
    collected = [e for e in events if e["event"] == "worker_cost_collected"]
    assert len(collected) == 1 and collected[0]["payload"]["cost_usd"] == 0.528


async def test_broker_success_records_cost_without_touching_result(tmp_path, monkeypatch):
    """[AC-4] 正常終了 run も summary に worker 費用を残すが、戻り値（失敗なし = None）は変えない。 # [LOGIC]"""
    result, _events, summary = await _run_broker_with_worker_cost(
        tmp_path, monkeypatch, audio_failure=None, costs=[0.1, 0.2]
    )

    assert result is None
    assert summary["worker_cost_usd"] == pytest.approx(0.3)
    assert summary["worker_turn_count"] == 2


async def test_broker_records_when_worker_runlog_is_missing(tmp_path, monkeypatch):
    """[AC-4] worker の RunLog が見つからなければ費用 0 と区別して「見つからない」を残す。 # [LOGIC]"""
    result, events, summary = await _run_broker_with_worker_cost(
        tmp_path, monkeypatch, audio_failure="ホストに参加を拒否されました", costs=None
    )

    assert result == "ホストに参加を拒否されました"
    assert "worker_cost_usd" not in summary
    missing = [e for e in events if e["event"] == "worker_cost_unavailable"]
    assert missing and missing[0]["payload"]["reason"] == "worker_runlog_not_found"


@pytest.mark.parametrize(
    ("costs", "expected_cost", "expected_unknown", "note"),
    [
        ([None, None], None, 2, "worker の LLM 費用不明 / 2 turn"),
        ([0.1, None], 0.1, 1, "worker の LLM 費用 判明分 $0.10 / 2 turn が発生済み、1 turn は費用不明"),
        ([0.0], 0.0, 0, "worker の LLM 費用 $0.00 / 1 turn が発生済み"),
        ([], 0.0, 0, ""),
    ],
)
async def test_broker_distinguishes_unknown_worker_cost(
    tmp_path, monkeypatch, costs, expected_cost, expected_unknown, note
):
    result, events, summary = await _run_broker_with_worker_cost(
        tmp_path, monkeypatch, audio_failure="入室失敗", costs=costs
    )

    assert result is not None
    if note:
        assert note in result
    else:
        assert result == "入室失敗"
    assert summary["worker_turn_count"] == len(costs)
    assert summary["worker_run_id"].endswith("-listen-worker")
    collected = next(e["payload"] for e in events if e["event"] == "worker_cost_collected")
    assert collected["turn_count"] == len(costs)
    if expected_cost is None:
        assert "worker_cost_usd" not in summary
        assert "cost_usd" not in collected
    else:
        assert summary["worker_cost_usd"] == expected_cost
        assert collected["cost_usd"] == expected_cost
    if expected_unknown:
        assert summary["worker_cost_unreported_turns"] == expected_unknown
        assert collected["worker_cost_unreported_turns"] == expected_unknown
    else:
        assert "worker_cost_unreported_turns" not in summary
        assert "worker_cost_unreported_turns" not in collected


def test_run_listen_failure_shows_message_on_console_and_wire(tmp_path, monkeypatch):
    """[AC-4] 失敗文言（worker 費用入り）が TUI 破棄後のコンソールと wire ``warning`` に出る。 # [LOGIC]"""
    import io

    failure = "ホストに参加を拒否されました（worker の LLM 費用 $0.53 / 1 turn が発生済み）"

    async def _fake_listen(*_a, **_k):
        return failure

    printed: list[str] = []
    monkeypatch.setattr(listen, "_listen", _fake_listen)
    monkeypatch.setattr(listen.console, "print", lambda *a, **_k: printed.append(" ".join(map(str, a))))
    wire = io.StringIO()

    with pytest.raises(SystemExit):
        listen.run_listen(str(tmp_path), wire_out=wire)

    warnings = [e["payload"]["message"] for e in _wire_records(wire) if e["event"] == "warning"]
    assert any("$0.53" in m for m in warnings)
    assert any("$0.53" in line for line in printed)
    listen_failed = [
        e
        for e in read_runlog_events(next((project_logs(tmp_path) / "shepherd").glob("*-listen")))
        if e["event"] == "listen_failed"
    ]
    assert "$0.53" in listen_failed[0]["payload"]["error"]


# --------------------------------------------------------------------------- #
# #2196 AC-7: listen の host（``_listen``）が中断・例外・音声取得失敗で終わったら、Slack 初投稿を
# 理由つきで「途中中断」に書き換える。音声取得失敗は post-meeting の「入力なし」より先に刻む。
# --------------------------------------------------------------------------- #
class _FakeMic:
    """音源の代役。broker を差し替えるので、中身は使われない。"""


def _patch_listen_host(monkeypatch, *, broker, post_meeting_calls: list, marked: list):
    monkeypatch.setattr(listen, "resolve_notification_plan", lambda *_a, **_k: listen.NotificationPlan(None))
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *_a, **_k: None)
    monkeypatch.setattr(listen, "_install_stop_signal_handlers", lambda _stop: None)
    # 戻り値は (mic, system_src, transcript_store, post_chat)。listen モードなので会議チャットの口は None。
    monkeypatch.setattr(listen, "_build_listen_ports", lambda *_a, **_k: (_FakeMic(), None, object(), None))
    monkeypatch.setattr(listen, "_use_broker", lambda **_k: True)
    monkeypatch.setattr(listen, "_run_listen_broker", broker)

    async def _post_meeting(*_a, **_k):
        post_meeting_calls.append(1)

    monkeypatch.setattr(listen, "_run_post_meeting_confined", _post_meeting)

    async def _spy(self, reason):
        marked.append(reason)

    monkeypatch.setattr(listen.ShepherdBroadcast, "mark_abandoned", _spy)


async def _run_host_listen(tmp_path):
    import io

    return await listen._listen(tmp_path, project_type="strategy", wire_out=io.StringIO())


@pytest.mark.asyncio
async def test_sleep_request_released_after_recording_before_minutes(tmp_path, monkeypatch):
    import io
    from unittest.mock import Mock

    order = []

    async def broker(*_a, **_k):
        order.append("capture")

    _patch_listen_host(monkeypatch, broker=broker, post_meeting_calls=[], marked=[])

    async def minutes(*_a, **_k):
        order.append("minutes")

    inhibitor = Mock()
    inhibitor.close.side_effect = lambda: order.append("released")
    monkeypatch.setattr(listen, "_run_post_meeting_confined", minutes)
    await listen._listen(tmp_path, project_type="strategy", wire_out=io.StringIO(), sleep_inhibitor=inhibitor)
    assert order == ["capture", "released", "minutes"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "expected"),
    [(KeyboardInterrupt(), "interrupted"), (asyncio.CancelledError(), "interrupted"), (RuntimeError("boom"), "error")],
)
async def test_listen_marks_thread_abandoned_on_abnormal_exit(tmp_path, monkeypatch, raised, expected):
    async def _broker(*_a, **_k):
        raise raised

    marked: list = []
    post_meeting_calls: list = []
    _patch_listen_host(monkeypatch, broker=_broker, post_meeting_calls=post_meeting_calls, marked=marked)

    with pytest.raises(type(raised)):
        await _run_host_listen(tmp_path)

    assert marked == [expected]
    assert post_meeting_calls == []


@pytest.mark.asyncio
async def test_listen_marks_audio_never_ready_before_post_meeting(tmp_path, monkeypatch):
    order: list = []

    async def _broker(*_a, **_k):
        return "音声を一度も取得できませんでした"

    marked: list = []
    post_meeting_calls: list = []
    _patch_listen_host(monkeypatch, broker=_broker, post_meeting_calls=post_meeting_calls, marked=marked)

    async def _spy(self, reason):
        order.append(f"mark:{reason}")

    async def _post_meeting(*_a, **_k):
        order.append("post_meeting")

    monkeypatch.setattr(listen.ShepherdBroadcast, "mark_abandoned", _spy)
    monkeypatch.setattr(listen, "_run_post_meeting_confined", _post_meeting)

    assert await _run_host_listen(tmp_path) == "音声を一度も取得できませんでした"
    assert order == ["mark:audio_never_ready", "post_meeting"]


@pytest.mark.asyncio
async def test_listen_normal_end_does_not_mark(tmp_path, monkeypatch):
    async def _broker(*_a, **_k):
        return None

    marked: list = []
    post_meeting_calls: list = []
    _patch_listen_host(monkeypatch, broker=_broker, post_meeting_calls=post_meeting_calls, marked=marked)

    assert await _run_host_listen(tmp_path) is None
    assert marked == []
    assert post_meeting_calls == [1]


def test_legacy_tool_activity_is_ignored():
    """過去ログは残るが送り手のないtool IPCは再生しない。"""
    with pytest.raises(ValueError, match="unknown event kind"):
        event_from_json_line('{"event":"tool","tool":"Read","summary":"old"}')


@pytest.mark.asyncio
async def test_recording_marker_exists_only_while_recording(tmp_path, monkeypatch):
    """録音中の目印（Issue #306）は録音中だけ置かれ、会議後処理に入る前に消え、終了後も残らない。"""
    from doggies.commands.shepherd.listen_ipc import LISTEN_RECORDING_FILENAME

    seen: dict[str, bool] = {}

    def _marker_exists() -> bool:
        return any((tmp_path / ".doggies" / "sessions").glob(f"*/{LISTEN_RECORDING_FILENAME}"))

    async def _broker(*_a, **_k):
        seen["recording"] = _marker_exists()

    _patch_listen_host(monkeypatch, broker=_broker, post_meeting_calls=[], marked=[])

    async def _post_meeting(*_a, **_k):
        seen["post_meeting"] = _marker_exists()

    monkeypatch.setattr(listen, "_run_post_meeting_confined", _post_meeting)

    await _run_host_listen(tmp_path)
    assert seen == {"recording": True, "post_meeting": False}
    assert not _marker_exists()


@pytest.mark.asyncio
async def test_recording_marker_removed_on_abnormal_exit(tmp_path, monkeypatch):
    from doggies.commands.shepherd.listen_ipc import LISTEN_RECORDING_FILENAME

    async def _broker(*_a, **_k):
        raise RuntimeError("boom")

    _patch_listen_host(monkeypatch, broker=_broker, post_meeting_calls=[], marked=[])
    with pytest.raises(RuntimeError):
        await _run_host_listen(tmp_path)
    assert not any((tmp_path / ".doggies" / "sessions").glob(f"*/{LISTEN_RECORDING_FILENAME}"))


@pytest.mark.asyncio
async def test_unremovable_recording_marker_does_not_block_post_meeting(tmp_path, monkeypatch):
    """目印を消せなくても（アクセス拒否等）会議後処理へ進む。目印は見つけ直しの補助にすぎない（Issue #306）。"""
    from doggies.commands.shepherd.listen_ipc import LISTEN_RECORDING_FILENAME

    async def _broker(*_a, **_k):
        # 目印をファイルでなく中身のあるディレクトリに差し替える（unlink が OSError になる）。
        (marker,) = (tmp_path / ".doggies" / "sessions").glob(f"*/{LISTEN_RECORDING_FILENAME}")
        marker.unlink()
        marker.mkdir()
        (marker / "keep").touch()

    _patch_listen_host(monkeypatch, broker=_broker, post_meeting_calls=[], marked=[])
    reached: list[bool] = []

    async def _post_meeting(*_a, **_k):
        reached.append(True)

    monkeypatch.setattr(listen, "_run_post_meeting_confined", _post_meeting)

    await _run_host_listen(tmp_path)
    assert reached == [True]
