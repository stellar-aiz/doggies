"""``commands/shepherd/post_meeting.py::_broadcast_minutes`` の #1365 対応テスト。

Slack 投稿の soft-fail が、RunLog だけでなく post-meeting の端末出力にも見える形で伝わることを
検証する（``ShepherdBroadcast.on_minutes`` の戻り値 = 失敗理由 or ``None`` を経由）。実 Slack には
触れず、``broadcast`` を ``AsyncMock`` で置き換える。端末出力は
``doggies.commands.shepherd.post_meeting.console`` を patch して呼び出しを記録する
（``tests/commands/test_shepherd.py::TestRenderPostMeetingEvents`` と同じ検証方針）。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.console_encoding import MARK_WARN
from doggies.commands.shepherd.post_meeting import PostMeetingResult, _broadcast_minutes

from .conftest import FakeTranscript

pytestmark = pytest.mark.asyncio


def _generated(minutes_path: Path | None = Path("/tmp/x.md")) -> PostMeetingResult:
    return PostMeetingResult(minutes_path=minutes_path, summary_text="要約です")


def _listen_config(tmp_path, *, session_ts="20260101-120000", slack_enabled=True):
    """confined post-meeting を回すための最小 ``ListenSessionConfig``（2 つの test クラスが共有）。"""
    from doggies.domain.shepherd.types import ListenSessionConfig

    return ListenSessionConfig(
        abs_dir=tmp_path, session_ts=session_ts, slack_enabled=slack_enabled, backend_name="claude"
    )


def _printed(mock_console) -> str:
    return "\n".join(str(a) for call in mock_console.print.call_args_list for a in call[0])


class TestBroadcastMinutesFailureSurfacing:
    # AC-2
    async def test_failure_prints_reason_and_diagnostic_hint(self):
        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = "channel_not_found"
        with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
            await _broadcast_minutes(broadcast, _generated(), frozenset({"slack"}))
        text = _printed(mock_console)
        assert "channel_not_found" in text
        assert "doggies connector test <名前>" in text
        assert "1_Communication/Minutes/" in text

    # AC-3: 投稿成功時は警告行が出ない（誤検知なし）。ステップ表示自体は従来どおり出る
    async def test_success_prints_no_warning(self):
        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = None
        with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
            await _broadcast_minutes(broadcast, _generated(), frozenset({"slack"}))
        text = _printed(mock_console)
        assert MARK_WARN not in text
        assert "通知先に投稿" in text

    # AC-4: 投稿失敗時も例外を伝播しない（post-meeting 全体の exit code は変わらない）
    async def test_failure_does_not_raise(self):
        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = "channel_not_found"
        with patch("doggies.commands.shepherd.post_meeting.console"):
            await _broadcast_minutes(broadcast, _generated(), frozenset({"slack"}))

    async def test_slack_not_selected_replies_skip_without_posting(self):
        """#2196 AC-11: 議事録ありで slack 未選択なら投稿せず「スキップした」reply だけを出す。"""
        broadcast = AsyncMock()
        with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
            await _broadcast_minutes(broadcast, _generated(), frozenset({"minutes"}))
        broadcast.on_minutes.assert_not_called()
        broadcast.on_slack_step_skipped.assert_awaited_once()
        broadcast.mark_abandoned.assert_not_called()
        mock_console.print.assert_not_called()

    async def test_no_minutes_skips_entirely(self):
        """#1700: 議事録が無いときは投稿しない（「会議後処理完了」だけが流れるのを防ぐ）。"""
        broadcast = AsyncMock()
        with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
            await _broadcast_minutes(broadcast, PostMeetingResult(), frozenset({"slack"}))
        broadcast.on_minutes.assert_not_called()
        broadcast.on_slack_step_skipped.assert_not_called()
        mock_console.print.assert_not_called()


class TestAbandonAtPostMeetingEnd:
    """#2196 AC-8: post-meeting の結末ごとに初投稿を書き換えるか（confined 経路。#3352 で唯一の経路）。"""

    async def _run_confined(self, tmp_path, monkeypatch, rc, result):
        from doggies.commands.shepherd import post_meeting as pm

        async def _fake_begin(*_a, **_k):
            return frozenset({"minutes", "slack"})

        async def _fake_generate(*_a, **_k):
            return rc, result

        monkeypatch.setattr(pm, "_begin_post_meeting", _fake_begin)
        monkeypatch.setattr(pm, "generate_minutes_confined", _fake_generate)
        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = None
        with patch("doggies.commands.shepherd.post_meeting.console"):
            await pm._run_post_meeting_confined(
                _listen_config(tmp_path),
                broadcast=broadcast,
                transcript=FakeTranscript(),
                interactive=False,
            )
        return broadcast

    async def test_minutes_usage_records_result_without_detail(self, tmp_path, monkeypatch):
        from doggies.commands.usage import iter_events

        minutes = tmp_path / "機密.md"
        minutes.write_text("機密")
        await self._run_confined(tmp_path, monkeypatch, 0, PostMeetingResult(minutes_path=minutes, summary_text="機密"))
        await self._run_confined(tmp_path, monkeypatch, 1, PostMeetingResult(error_kind="failed", error_message="機密"))
        rows = list(iter_events(tmp_path))
        assert [(r["feature"], r["artifact"], r["outcome"]) for r in rows] == [
            ("result", "minutes", "completed"),
            ("result", "minutes", "failed"),
        ]
        assert "機密" not in str(rows)

    async def test_failed_post_meeting_does_not_mark(self, tmp_path, monkeypatch):
        result = PostMeetingResult(error_kind="post_meeting_minutes_failed", error_message="boom")
        broadcast = await self._run_confined(tmp_path, monkeypatch, 1, result)
        broadcast.mark_abandoned.assert_not_called()
        broadcast.on_minutes.assert_not_called()

    async def test_completed_post_meeting_does_not_mark(self, tmp_path, monkeypatch):
        minutes = tmp_path / "m.md"
        minutes.write_text("# m\n", encoding="utf-8")

        broadcast = await self._run_confined(
            tmp_path, monkeypatch, 0, PostMeetingResult(minutes_path=minutes, summary_text="要約")
        )
        broadcast.mark_abandoned.assert_not_called()
        broadcast.on_minutes.assert_awaited_once()


class TestSlackStepFailureEvent:
    """#2072: slack の soft-fail も ``PostMeetingStepFailed`` として console と wire の 2 面へ出る。"""

    @staticmethod
    def _envelopes(wire) -> list[dict]:
        import json

        return [json.loads(ln) for ln in wire.getvalue().splitlines() if ln]

    # AC-1
    async def test_failure_reaches_wire_as_step_failed(self):
        import io

        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = "channel_not_found"
        wire = io.StringIO()
        with patch("doggies.commands.shepherd.post_meeting.console"):
            await _broadcast_minutes(broadcast, _generated(), frozenset({"slack"}), wire_out=wire)
        failed = [e for e in self._envelopes(wire) if e["event"] == "post_meeting_step_failed"]
        assert len(failed) == 1
        assert failed[0]["payload"] == {"step": "slack", "error": "channel_not_found"}
        assert failed[0]["level"] == "warn"

    async def test_success_emits_nothing_to_wire(self):
        import io

        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = None
        wire = io.StringIO()
        with patch("doggies.commands.shepherd.post_meeting.console"):
            await _broadcast_minutes(broadcast, _generated(), frozenset({"slack"}), wire_out=wire)
        assert wire.getvalue() == ""

    # AC-2: 汎用 renderer に寄せても #1365 の 2 行（診断導線つき）が消えない。pdf 側は汎用文言のまま
    async def test_renderer_keeps_diagnostic_hint_only_for_slack(self):
        from doggies.commands.shepherd.post_meeting import _render_and_emit
        from doggies.domain.shepherd import events as ev

        with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
            _render_and_emit(ev.PostMeetingStepFailed("slack", "invalid_auth"), None)
        slack_text = _printed(mock_console)
        assert "通知先への投稿に失敗しました: invalid_auth" in slack_text
        assert "doggies connector test <名前>" in slack_text

        with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
            _render_and_emit(ev.PostMeetingStepFailed("pdf", "boom"), None)
        pdf_text = _printed(mock_console)
        assert "PDF 版も作成に失敗しました（議事録は保存済み）: boom" in pdf_text
        assert "doggies connector test <名前>" not in pdf_text

    # AC-3: Slack が落ちても run は failed に反転しない（minutes_written は出る / post_meeting_failed は出ない）
    async def test_slack_failure_keeps_run_completed(self, tmp_path, monkeypatch):
        import io
        import json

        from doggies.commands.shepherd import post_meeting as pm
        from doggies.services.runlog import RunLog

        minutes = tmp_path / "m.md"
        minutes.write_text("# m\n", encoding="utf-8")

        async def _fake_confined(*_a, **_k):
            return 0, PostMeetingResult(minutes_path=minutes, summary_text="要約です")

        async def _fake_begin(*_a, **_k):
            return frozenset({"minutes", "slack"})

        monkeypatch.setattr(pm, "_begin_post_meeting", _fake_begin)
        monkeypatch.setattr(pm, "generate_minutes_confined", _fake_confined)
        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = "not_in_channel"
        wire = io.StringIO()

        with patch("doggies.commands.shepherd.post_meeting.console"):
            with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen"):
                await pm._run_post_meeting_confined(
                    _listen_config(tmp_path),
                    broadcast=broadcast,
                    transcript=FakeTranscript(),
                    interactive=False,
                    wire_out=wire,
                )

        names = [e["event"] for e in self._envelopes(wire)]
        assert "minutes_written" in names
        assert "post_meeting_failed" not in names
        assert names.count("post_meeting_step_failed") == 1
        runlog_dir = next((project_logs(tmp_path) / "shepherd").iterdir())
        assert json.loads((runlog_dir / "summary.json").read_text(encoding="utf-8"))["status"] == "completed"


class TestPostMeetingConfined:
    """#1438: 会議直後の post-meeting は LLM を confined プロセスへ出し、host は egress だけ担う。"""

    async def test_minutes_llm_runs_confined_and_host_broadcasts_sidecar(self, tmp_path, monkeypatch):
        """AC-9/AC-10: 議事録生成は run_confined へ、投稿は sidecar を読んだ host が行う。"""
        import json

        from doggies.commands.shepherd import post_meeting as pm
        from doggies.paths import SESSIONS_DIR

        session_ts = "20260101-120000"
        session_dir = tmp_path / SESSIONS_DIR / session_ts
        session_dir.mkdir(parents=True)
        minutes = tmp_path / "1_Communication" / "Minutes" / "20260101_議事録.md"
        minutes.parent.mkdir(parents=True)
        minutes.write_text("# 議事録", encoding="utf-8")
        seen: dict = {}

        def _fake_run_confined(argv, *, project_dir, backend_name, hydrate_globs):
            seen["argv"] = argv
            seen["project_dir"] = project_dir
            seen["hydrate_globs"] = hydrate_globs
            # confined 子が sidecar を書く（host はこれを読み戻す）
            (session_dir / ".post-meeting-result.json").write_text(
                json.dumps({"minutes_rel": "1_Communication/Minutes/20260101_議事録.md", "summary_text": "要約です"}),
                encoding="utf-8",
            )
            return 0

        monkeypatch.setattr("doggies.services.confinement.run_confined", _fake_run_confined)
        broadcast = AsyncMock()
        broadcast.on_minutes.return_value = None

        with patch("doggies.commands.shepherd.post_meeting.console"):
            await pm._run_post_meeting_confined(
                _listen_config(tmp_path, session_ts=session_ts),
                broadcast=broadcast,
                transcript=FakeTranscript(),
                interactive=False,
            )

        # LLM は confined プロセス（位置引数 DIR + --session-ts）で走る
        assert seen["argv"][:3] == ["shepherd", "post-meeting-minutes", "/work"]
        assert session_ts in seen["argv"]
        assert seen["project_dir"] == tmp_path
        assert any("transcript.txt" in g for g in seen["hydrate_globs"])
        # host が sidecar を読んで Slack へ投稿する（egress = host invariant）
        broadcast.on_minutes.assert_awaited_once()
        assert broadcast.on_minutes.await_args.args[0] == minutes.resolve()
        assert broadcast.on_minutes.await_args.args[1] == "要約です"

    async def test_empty_transcript_skips_confined_run(self, tmp_path, monkeypatch):
        from doggies.commands.shepherd import post_meeting as pm

        def _fail(*_a, **_k):
            raise AssertionError("transcript が空なら confined 実行しない")

        monkeypatch.setattr("doggies.services.confinement.run_confined", _fail)
        with patch("doggies.commands.shepherd.post_meeting.console"):
            await pm._run_post_meeting_confined(
                _listen_config(tmp_path),
                broadcast=AsyncMock(),
                transcript=FakeTranscript("   "),
                interactive=False,
            )

    async def test_nonzero_exit_reports_failure_and_skips_broadcast(self, tmp_path, monkeypatch, capsys):
        from doggies.commands.shepherd import post_meeting as pm

        monkeypatch.setattr("doggies.services.confinement.run_confined", lambda *_a, **_k: 3)
        broadcast = AsyncMock()
        with patch("doggies.commands.shepherd.post_meeting.console"):
            await pm._run_post_meeting_confined(
                _listen_config(tmp_path),
                broadcast=broadcast,
                transcript=FakeTranscript(),
                interactive=False,
            )
        assert "exit 3" in capsys.readouterr().err
        broadcast.on_minutes.assert_not_awaited()


class TestPostMeetingConfinedFailurePropagation:
    """#1700: confined 子の失敗が親で成功へ反転しない。

    2026-08-10 の事故では、子が議事録を作れなかったのに親が
    ``PostMeetingCompleted(minutes_path=None)`` を捏造し、wire には ``minutes_written(path=null)``、
    Slack には「会議後処理完了」、RunLog には ``status: completed`` が残った。
    """

    async def _run(self, tmp_path, monkeypatch, *, rc: int, sidecar: dict | None):
        import io
        import json

        from doggies.commands.shepherd import post_meeting as pm
        from doggies.paths import SESSIONS_DIR
        from doggies.services.runlog import RunLog

        session_ts = "20260101-120000"
        session_dir = tmp_path / SESSIONS_DIR / session_ts
        session_dir.mkdir(parents=True)
        (session_dir / "transcript.txt").write_text("発言", encoding="utf-8")

        def _fake_run_confined(_argv, **_kwargs):
            if sidecar is not None:
                (session_dir / ".post-meeting-result.json").write_text(json.dumps(sidecar), encoding="utf-8")
            return rc

        monkeypatch.setattr("doggies.services.confinement.run_confined", _fake_run_confined)
        monkeypatch.setattr(pm, "install_user_skills", lambda *a, **k: None)
        monkeypatch.setattr(pm, "resolve_project_type", lambda *a, **k: "strategy")
        broadcast = AsyncMock()
        wire = io.StringIO()

        with patch("doggies.commands.shepherd.post_meeting.console"):
            with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen"):
                await pm._run_post_meeting_confined(
                    _listen_config(tmp_path, session_ts=session_ts),
                    broadcast=broadcast,
                    transcript=FakeTranscript(),
                    interactive=False,
                    wire_out=wire,
                )
        runlog_dir = next((project_logs(tmp_path) / "shepherd").iterdir())
        summary = json.loads((runlog_dir / "summary.json").read_text(encoding="utf-8"))
        return broadcast, wire.getvalue(), summary

    async def test_child_failure_surfaces_and_marks_the_parent_failed(self, tmp_path, monkeypatch, capsys):
        """[LOGIC][AC-3][AC-4][AC-6] 子の失敗理由が親の terminal / wire / RunLog に届き、Slack へは出ない。"""
        broadcast, wire, summary = await self._run(
            tmp_path,
            monkeypatch,
            rc=1,
            sidecar={
                "error_kind": "post_meeting_minutes_failed",
                "error_message": "stream disconnected before completion",
            },
        )

        # 真因（子が sidecar へ残したもの）が親に届く。"exit 1" だけに潰さない
        err = capsys.readouterr().err
        assert "stream disconnected before completion" in err
        # AC-6: 復旧導線（残っている transcript と再実行コマンド）
        assert "transcript.txt" in err
        assert "regenerate-minutes" in err
        # wire: post_meeting_failed は出る / minutes_written は出ない
        assert "post_meeting_failed" in wire
        assert "minutes_written" not in wire
        # AC-4: Slack へは一切投げない
        broadcast.on_minutes.assert_not_awaited()
        # AC-3: 親 run も completed を名乗らない
        assert summary["status"] == "failed"
        assert summary["failed_reasons"][0]["reason"] == "post_meeting_minutes_failed"

    async def test_zero_exit_without_minutes_is_still_a_failure(self, tmp_path, monkeypatch):
        """[LOGIC][AC-3] rc=0 でも議事録が無ければ ``PostMeetingCompleted`` を捏造しない。

        本件の反転はここで起きていた（子が exit 0 を返し、親が ``minutes_path=None`` の完了を作る）。
        """
        broadcast, wire, summary = await self._run(tmp_path, monkeypatch, rc=0, sidecar=None)

        assert "minutes_written" not in wire
        assert "post_meeting_failed" in wire
        broadcast.on_minutes.assert_not_awaited()
        assert summary["status"] == "failed"
