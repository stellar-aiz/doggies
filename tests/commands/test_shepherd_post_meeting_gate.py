"""``commands/shepherd/post_meeting.py::_begin_post_meeting`` の入力ガードのテスト（#1557）。

このガードは domain の ``_run_post_meeting`` より手前にあり、ここで切られると録音の
ファイル転写経路（#1557）へ一度も到達できない。``shepherd ingest`` で音声だけを
取り込んだセッション（#1294）は transcript を持たないので、「transcript が空」だけを
条件にすると音声取り込みが丸ごと死ぬ（実際に #1557 の実機検証で踏んだ）。
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

from doggies.commands.shepherd.post_meeting import _begin_post_meeting

from .conftest import FakeTranscript


async def _begin(transcript: FakeTranscript, session_dir: Path) -> tuple[frozenset[str] | None, list[dict]]:
    wire = io.StringIO()
    with patch("doggies.commands.shepherd.post_meeting.console"):
        steps = await _begin_post_meeting(
            transcript,
            interactive=False,
            slack_enabled=False,
            wire_out=wire,
            session_dir=session_dir,
        )
    envelopes = [json.loads(ln) for ln in wire.getvalue().strip().splitlines() if ln]
    return steps, envelopes


async def test_skip_without_input_marks_thread_abandoned(tmp_path: Path) -> None:
    """#2196 AC-6: transcript も録音も無いスキップは初投稿を「途中中断」に書き換える。"""
    from unittest.mock import AsyncMock

    broadcast = AsyncMock()
    with patch("doggies.commands.shepherd.post_meeting.console"):
        steps = await _begin_post_meeting(
            FakeTranscript(""),
            interactive=False,
            slack_enabled=True,
            wire_out=None,
            session_dir=tmp_path,
            broadcast=broadcast,
        )
    assert steps is None
    broadcast.mark_abandoned.assert_awaited_once_with("no_transcript_and_no_audio")


async def test_skips_when_neither_transcript_nor_audio(tmp_path: Path) -> None:
    """入力ゼロ（transcript 空 + 録音なし）は従来どおりスキップする。"""
    steps, envelopes = await _begin(FakeTranscript(""), tmp_path)

    assert steps is None
    assert "transcript も録音も無い" in envelopes[-1]["payload"]["message"]


async def test_proceeds_for_audio_only_session(tmp_path: Path) -> None:
    """[LOGIC] transcript が空でも録音があれば post-meeting へ進む（ingest 音声の唯一の経路）。"""
    (tmp_path / "audio.wav").write_bytes(b"\x00fake-audio")

    steps, envelopes = await _begin(FakeTranscript(""), tmp_path)

    assert steps == frozenset({"minutes"})
    # スキップ通知ではなく開始通知が出る（＝domain の転写経路まで進む）。
    assert [e["event"] for e in envelopes] == ["post_meeting_started"]


async def test_proceeds_when_transcript_has_content(tmp_path: Path) -> None:
    steps, _ = await _begin(FakeTranscript("[onsite] 発言"), tmp_path)

    assert steps == frozenset({"minutes"})
