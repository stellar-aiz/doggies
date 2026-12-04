"""TDD tests for systap.py — system audio capture service."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from doggies.services.systap import (
    _should_skip,
    binary_path,
    is_available,
    stream,
)


# ============================================================================
# binary_path — points to repo-internal Swift build
# ============================================================================


class TestBinaryPath:
    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Swift 版 systap は macOS 用。Windows 版の場所は tests/models/test_whisper.py で確かめる",
    )
    def test_returns_path_with_doggies_systap(self):
        p = binary_path()
        assert p.name == "doggies-systap"
        assert "swift" in str(p)
        assert ".build" in str(p)


# ============================================================================
# is_available — binary exists + macOS version check
# ============================================================================


class TestIsAvailable:
    def test_false_when_binary_not_exists(self):
        with patch("doggies.services.systap.binary_path") as mock_bp:
            mock_bp.return_value = MagicMock()
            mock_bp.return_value.exists.return_value = False
            assert is_available() is False

    def test_false_when_macos_too_old(self):
        with (
            patch("doggies.services.systap.binary_path") as mock_bp,
            patch("doggies.services.systap.platform") as mock_plat,
        ):
            mock_bp.return_value.exists.return_value = True
            mock_plat.system.return_value = "Darwin"
            mock_plat.mac_ver.return_value = ("12.7", ("", "", ""), "")
            assert is_available() is False

    def test_true_when_binary_exists_and_macos_13_0(self):
        with (
            patch("doggies.services.systap.binary_path") as mock_bp,
            patch("doggies.services.systap.platform") as mock_plat,
        ):
            mock_bp.return_value.exists.return_value = True
            mock_plat.system.return_value = "Darwin"
            mock_plat.mac_ver.return_value = ("13.0", ("", "", ""), "")
            assert is_available() is True

    def test_true_when_macos_15(self):
        with (
            patch("doggies.services.systap.binary_path") as mock_bp,
            patch("doggies.services.systap.platform") as mock_plat,
        ):
            mock_bp.return_value.exists.return_value = True
            mock_plat.system.return_value = "Darwin"
            mock_plat.mac_ver.return_value = ("15.0.1", ("", "", ""), "")
            assert is_available() is True

    def test_false_on_linux(self):
        with (
            patch("doggies.services.systap.binary_path") as mock_bp,
            patch("doggies.services.systap.platform") as mock_plat,
        ):
            mock_bp.return_value.exists.return_value = True
            mock_plat.system.return_value = "Linux"
            assert is_available() is False


# ============================================================================
# _should_skip — noise filtering for raw text from systap subprocess.
# The channel prefix is added downstream by domain/shepherd/session.py:
# _stream_with_prefix, so systap deals only in raw text here.
# ============================================================================


class TestShouldSkip:
    def test_empty_line(self):
        assert _should_skip("", "") is True

    def test_noise_line(self):
        assert _should_skip("(音楽)", "") is True

    def test_short_line(self):
        assert _should_skip("あ", "") is True

    def test_normal_speech(self):
        assert _should_skip("今日の議題について", "") is False

    def test_duplicate_skips(self):
        assert _should_skip("same", "same") is True

    def test_filler_only_line_skips(self):
        """Filler-only hallucinations from whisper must also be dropped on
        the systap side. Regression guard for #306 (verifies filler filter
        applies via shared is_noise even though it lives in whisper.py)."""
        assert _should_skip("うんうん", "") is True
        assert _should_skip("ごめんなさい", "") is True
        assert _should_skip("なるほど", "") is True

    def test_real_speech_with_filler_morpheme_is_not_skipped(self):
        assert _should_skip("ごめんなさい、遅れます", "") is False

    def test_whitespace_joined_filler_line_skips(self):
        """Whitespace-joined filler hallucinations must also be dropped on
        the systap side via shared is_noise. Regression guard for #453."""
        assert _should_skip("ごめん はい", "") is True
        assert _should_skip("ごちそう ごめん", "") is True


# ============================================================================
# stream — subprocess stdout → queue
# ============================================================================


class TestStream:
    async def test_lines_put_to_queue(self):
        queue: asyncio.Queue[str] = asyncio.Queue()

        proc = MagicMock()
        proc.stdout = MagicMock()
        # Return one line then EOF
        proc.stdout.readline = AsyncMock(side_effect=[b"test line\n", b""])
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock(return_value=0)
        proc.returncode = 0

        with patch("doggies.services.systap._start_systap_process", return_value=proc):
            await stream(queue)

        assert not queue.empty()
        line = queue.get_nowait()
        assert line == "test line"

    async def test_no_remote_prefix_added_by_systap(self):
        """systap must not prepend '[remote] ' — the channel prefix is owned
        by domain/shepherd/session.py:_stream_with_prefix. Double-prefix
        regression guard for #307."""
        queue: asyncio.Queue[str] = asyncio.Queue()

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(side_effect=[b"hello world\n", b""])
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock(return_value=0)
        proc.returncode = 0

        with patch("doggies.services.systap._start_systap_process", return_value=proc):
            await stream(queue)

        line = queue.get_nowait()
        assert not line.startswith("[remote]")

    async def test_within_line_dedup_applied(self):
        """systap must collapse consecutive near-duplicate tokens emitted by
        whisper-cli's chunk overlap (regression guard for #305)."""
        queue: asyncio.Queue[str] = asyncio.Queue()

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(side_effect=["了解です 了解です\n".encode(), b""])
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock(return_value=0)
        proc.returncode = 0

        with patch("doggies.services.systap._start_systap_process", return_value=proc):
            await stream(queue)

        line = queue.get_nowait()
        assert line == "了解です"

    async def test_noise_lines_filtered(self):
        queue: asyncio.Queue[str] = asyncio.Queue()

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(side_effect=[b"(music)\n", b""])
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock(return_value=0)
        proc.returncode = 0

        with patch("doggies.services.systap._start_systap_process", return_value=proc):
            await stream(queue)

        assert queue.empty()

    async def test_ready_event_set_on_ready_signal(self):
        queue: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(side_effect=[b"[systap:ready]\n", b"hello\n", b""])
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock(return_value=0)
        proc.returncode = 0

        with patch("doggies.services.systap._start_systap_process", return_value=proc):
            await stream(queue, ready_event=ready)

        assert ready.is_set()
        # ready signal itself should not appear in queue
        lines = []
        while not queue.empty():
            lines.append(queue.get_nowait())
        assert "[systap:ready]" not in lines
        assert "hello" in lines


# ============================================================================
# stream — cleanup on cancellation / abnormal exit
# ============================================================================


class TestStreamCleanup:
    async def test_terminate_called_on_cancellation(self):
        """CancelledError で stream が中断されても subprocess を SIGTERM で確実にキル。"""
        queue: asyncio.Queue[str] = asyncio.Queue()
        stop = asyncio.Event()

        async def blocking_readline():
            await stop.wait()
            return b""

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = blocking_readline
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.returncode = None
        proc.terminate = MagicMock(side_effect=lambda: setattr(proc, "returncode", -15))
        proc.kill = MagicMock()
        proc.wait = AsyncMock(return_value=-15)

        with patch("doggies.services.systap._start_systap_process", return_value=proc):
            task = asyncio.create_task(stream(queue))
            # yield a few times so stream() reaches the blocking readline
            for _ in range(3):
                await asyncio.sleep(0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        proc.terminate.assert_called_once()
        proc.kill.assert_not_called()

    async def test_kill_fallback_when_terminate_hangs(self):
        """SIGTERM 後 wait() が timeout したら SIGKILL フォールバック。"""
        queue: asyncio.Queue[str] = asyncio.Queue()

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(return_value=b"")  # immediate EOF
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.returncode = None  # still alive even after stdout EOF
        proc.terminate = MagicMock()
        proc.kill = MagicMock(side_effect=lambda: setattr(proc, "returncode", -9))
        proc.wait = AsyncMock(return_value=-9)

        async def fast_timeout(awaitable, timeout):
            # stream() は proc.wait()（coroutine）だけでなく stderr drain の
            # shield（Future）も wait_for に渡す（#552）。close() を持つのは前者だけ。
            close = getattr(awaitable, "close", None)
            if close is not None:
                close()
            raise asyncio.TimeoutError()

        with (
            patch("doggies.services.systap._start_systap_process", return_value=proc),
            patch("asyncio.wait_for", side_effect=fast_timeout),
        ):
            await stream(queue)

        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()

    async def test_terminate_skipped_when_already_exited(self):
        """正常終了した subprocess には terminate/kill を呼ばない。"""
        queue: asyncio.Queue[str] = asyncio.Queue()

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock(return_value=0)
        proc.terminate = MagicMock()
        proc.kill = MagicMock()
        proc.returncode = 0

        with patch("doggies.services.systap._start_systap_process", return_value=proc):
            await stream(queue)

        proc.terminate.assert_not_called()
        proc.kill.assert_not_called()

    async def test_stderr_drain_task_cancelled_on_cleanup(self):
        """stderr ドレインタスクが finally で必ず cancel される（リーク防止）。"""
        queue: asyncio.Queue[str] = asyncio.Queue()

        # stderr.readline blocks forever until the drain task is cancelled
        stderr_block = asyncio.Event()

        async def blocking_stderr_readline():
            await stderr_block.wait()
            return b""

        proc = MagicMock()
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.stderr = MagicMock()
        proc.stderr.readline = blocking_stderr_readline
        proc.wait = AsyncMock(return_value=0)
        proc.terminate = MagicMock()
        proc.kill = MagicMock()
        proc.returncode = 0

        stderr_tasks: list[asyncio.Task] = []
        real_create_task = asyncio.create_task

        def record_create_task(coro, *args, **kwargs):
            t = real_create_task(coro, *args, **kwargs)
            stderr_tasks.append(t)
            return t

        with (
            patch("doggies.services.systap._start_systap_process", return_value=proc),
            patch(
                "doggies.services.systap.asyncio.create_task",
                side_effect=record_create_task,
            ),
        ):
            await stream(queue)

        assert stderr_tasks, "expected stream() to spawn a stderr drain task"
        assert stderr_tasks[0].done() or stderr_tasks[0].cancelled()


class TestStartSystapProcessModelResolution:
    """AC-4: whisper backend の --model が `--language` 解決結果を指す（#860）。"""

    async def test_model_arg_language_resolved(self):
        from doggies.models.settings import Settings
        from doggies.models.whisper import MODELS, WhisperConfig, model_dir
        from doggies.services.systap import _start_systap_process

        cfg = Settings(whisper=WhisperConfig(model={"ja": "kotoba-v2", "en": "large-v3-turbo"}))
        with (
            patch.object(Settings, "load_user", return_value=cfg),
            # preflight（モデル存在確認, #901）は本テストの関心外なので no-op 化する。
            patch("doggies.services.systap._require_model"),
            # Windows だけが whisper-cli の場所を引く。手元に whisper-cli が無くても落ちないよう差し替える。
            patch("doggies.services.systap.require_whisper_binary", return_value=Path("whisper-cli")),
            patch("doggies.services.systap.asyncio.create_subprocess_exec", new=AsyncMock()) as exec_mock,
        ):
            await _start_systap_process(stt_backend="whisper", source="system", language="en")

        args = list(exec_mock.call_args.args)
        assert args[args.index("--model") + 1] == str(model_dir() / MODELS["large-v3-turbo"].file)
        assert args[args.index("--language") + 1] == "en"


class TestStartSystapProcessPreflight:
    """systap whisper-cli 経路もモデル未DLを起動前に検知して明示エラーにする（#901）。

    マイク側 (#900) と対称に、欠落モデルを subprocess 起動前に source-neutral な
    ``AudioSourceUnavailable``（取得導線つき）へ変換する。whisper-stream バイナリの有無は
    systap 経路では check しない（Swift binary が whisper-cli を内包するため）。
    """

    async def test_whisper_missing_model_raises_with_deps_ensure_hint(self, tmp_path):
        """#901-AC1: 未DLモデル時、起動前に取得導線つきで送出する（無言失敗にしない）。 # [LOGIC]"""
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.models.settings import Settings
        from doggies.models.whisper import WhisperConfig
        from doggies.services.systap import _start_systap_process

        cfg = Settings(whisper=WhisperConfig())
        missing_model = tmp_path / "ggml-missing.bin"  # 存在しない
        with (
            patch.object(Settings, "load_user", return_value=cfg),
            patch.object(WhisperConfig, "model_path", return_value=missing_model),
            # 起動前に raise されるので create_subprocess_exec へは到達しない（到達したら失敗）。
            patch(
                "doggies.services.systap.asyncio.create_subprocess_exec",
                new=AsyncMock(side_effect=AssertionError("subprocess must not start when model is missing")),
            ),
        ):
            with pytest.raises(AudioSourceUnavailable) as exc_info:
                await _start_systap_process(stt_backend="whisper", source="system", language="ja")
        msg = exc_info.value.message
        assert str(missing_model) in msg
        assert "doggies deps ensure --stt-models" in msg

    async def test_unknown_language_fallback_reports_key_and_configuration_path(self, tmp_path):
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.models.settings import Settings
        from doggies.models.whisper import WhisperConfig
        from doggies.services.systap import _start_systap_process

        cfg = Settings(whisper=WhisperConfig())
        missing_model = tmp_path / "ggml-large-v3-turbo.bin"
        with (
            patch.object(Settings, "load_user", return_value=cfg),
            patch.object(WhisperConfig, "model_path", return_value=missing_model),
        ):
            with pytest.raises(AudioSourceUnavailable) as exc_info:
                await _start_systap_process(stt_backend="whisper", source="system", language="de")
        msg = exc_info.value.message
        assert "解決言語: de" in msg
        assert "モデルキー: large-v3-turbo" in msg
        assert "状態: missing" in msg
        assert 'whisper.model に {"de": "large-v3-turbo"}' in msg
        assert "doggies deps ensure --stt-models" in msg

    async def test_whisper_present_model_starts(self, tmp_path, write_ggml_model):
        """#901-AC2: DL済みモデルでは従来どおり起動し --model を渡す（回帰なし）。 # [LOGIC]"""
        from doggies.models.settings import Settings
        from doggies.models.whisper import MODELS, WhisperConfig
        from doggies.services.systap import _start_systap_process

        cfg = Settings(whisper=WhisperConfig())
        # ja の既定モデル（サイズ一致が「取得済み」の条件になった。#1755）。
        present_model = write_ggml_model(tmp_path / "ggml-present.bin", MODELS["kotoba-v2"].size)
        with (
            patch.object(Settings, "load_user", return_value=cfg),
            patch.object(WhisperConfig, "model_path", return_value=present_model),
            # Windows だけが whisper-cli の場所を引く。手元に whisper-cli が無くても落ちないよう差し替える。
            patch("doggies.services.systap.require_whisper_binary", return_value=Path("whisper-cli")),
            patch("doggies.services.systap.asyncio.create_subprocess_exec", new=AsyncMock()) as exec_mock,
        ):
            await _start_systap_process(stt_backend="whisper", source="system", language="ja")

        args = list(exec_mock.call_args.args)
        assert args[args.index("--model") + 1] == str(present_model)

    async def test_native_skips_model_check(self, tmp_path):
        """#901-AC3: --stt=native は本変更の影響を受けない（モデル未DLでも check せず起動）。 # [LOGIC]"""
        from doggies.services.systap import _start_systap_process

        with (
            patch("doggies.services.systap._require_model") as require_mock,
            patch("doggies.services.systap.asyncio.create_subprocess_exec", new=AsyncMock()) as exec_mock,
        ):
            await _start_systap_process(stt_backend="native", source="system", language="ja")

        require_mock.assert_not_called()
        args = list(exec_mock.call_args.args)
        assert "--model" not in args


# ============================================================================
# Windows support (#1478) — same role/contract, different native binary
# ============================================================================


@contextlib.contextmanager
def _windows_host(*, binary_exists: bool, whisper_cli, version: str = "10.0.19045"):
    """Windows 実機を装う。``platform`` だけを差し替え、``sys.platform`` には触らない
    （グローバルに差し替えると遅延 import される stdlib まで巻き込む）。"""
    from doggies.services import systap as systap_mod

    with (
        patch.object(systap_mod, "binary_path") as bp,
        patch.object(systap_mod, "platform") as plat,
        patch.object(systap_mod, "find_whisper_binary", return_value=whisper_cli),
    ):
        bp.return_value.exists.return_value = binary_exists
        plat.system.return_value = "Windows"
        plat.version.return_value = version
        yield


class TestIsAvailableWindows:
    """AC-1: Windows では「systap バイナリ + whisper-cli.exe + OS 下限」で可否が決まる。"""

    _CLI = Path("C:/w/whisper-cli.exe")

    def test_true_when_binary_and_whisper_cli_present(self):
        """#1478-AC1: 両方揃っていれば True。 # [LOGIC]"""
        with _windows_host(binary_exists=True, whisper_cli=self._CLI):
            assert is_available() is True

    def test_false_when_binary_missing(self):
        """#1478-AC1: systap バイナリが無ければ False。 # [LOGIC]"""
        with _windows_host(binary_exists=False, whisper_cli=self._CLI):
            assert is_available() is False

    def test_false_when_whisper_cli_missing(self):
        """#1478-AC1: whisper-cli.exe が無ければ False（起動しても無言失敗するため）。 # [LOGIC]"""
        with _windows_host(binary_exists=True, whisper_cli=None):
            assert is_available() is False

    def test_false_before_windows_10_1703(self):
        """#1478: build 15063 未満は event-driven loopback が無音で止まるので対象外。 # [LOGIC]"""
        with _windows_host(binary_exists=True, whisper_cli=self._CLI, version="10.0.14393"):
            assert is_available() is False


class TestUnavailableHint:
    """system audio が使えないときの案内は platform ごとに別の導線を出す（#1478 / #1936）。

    Windows は真因（systap バイナリ欠落 / whisper-cli 欠落 / OS ビルド未対応）ごとに
    ``is_available()`` と同じ判定順序で別の導線を返す（#1936: 効かない導線を案内しない）。
    """

    def test_macos_hint_mentions_systap(self):
        from doggies.services import systap as systap_mod

        with patch.object(systap_mod.platform, "system", return_value="Darwin"):
            assert "doggies-systap" in systap_mod.unavailable_hint()

    def test_windows_hint_points_at_shepherd_setup_when_binary_present(self):
        """#1936-AC: systap バイナリはあるが whisper-cli が無いケース。 # [LOGIC]"""
        from doggies.services import systap as systap_mod

        with (
            patch.object(systap_mod, "binary_path") as mock_bp,
            patch.object(systap_mod.platform, "system", return_value="Windows"),
            patch.object(systap_mod, "find_whisper_binary", return_value=None),
            patch("doggies.services.whisper.sys.platform", "win32"),
        ):
            mock_bp.return_value.exists.return_value = True
            hint = systap_mod.unavailable_hint()
        assert "doggies shepherd setup" in hint
        assert "brew" not in hint

    def test_windows_hint_points_at_systap_setup_when_binary_missing(self):
        """#1936-AC: systap バイナリ自体が無いケースでは whisper.cpp/shepherd setup を
        案内しない（既に効かない導線を出していた回帰の防止）。 # [LOGIC]"""
        from doggies.services import systap as systap_mod

        with (
            patch.object(systap_mod, "binary_path") as mock_bp,
            patch.object(systap_mod.platform, "system", return_value="Windows"),
        ):
            mock_bp.return_value.exists.return_value = False
            hint = systap_mod.unavailable_hint()
        assert "doggies-systap" in hint
        assert "whisper.cpp" not in hint
        assert "shepherd setup" not in hint

    def test_windows_hint_no_whisper_cpp_mention_when_only_os_build_too_old(self):
        """#1936-AC: バイナリ・whisper-cli とも揃っているのに OS ビルドだけ古いケースでも
        whisper.cpp 導線は出さない（既に満たされているため）。 # [LOGIC]"""
        from doggies.services import systap as systap_mod

        with (
            patch.object(systap_mod, "binary_path") as mock_bp,
            patch.object(systap_mod.platform, "system", return_value="Windows"),
            patch.object(systap_mod, "find_whisper_binary", return_value=Path("C:/w/whisper-cli.exe")),
        ):
            mock_bp.return_value.exists.return_value = True
            hint = systap_mod.unavailable_hint()
        assert "whisper.cpp" not in hint
        assert "shepherd setup" not in hint


class TestStartSystapProcessWindowsWhisperCli:
    """Windows では whisper-cli を PATH 任せにせず Python が絶対パスを渡す（#1478）。"""

    async def test_whisper_cli_arg_passed_on_windows(self, tmp_path):
        """#1478: --whisper-cli に解決済みパスが載る。 # [LOGIC]"""
        from doggies.services import systap as systap_mod
        from doggies.services.systap import _start_systap_process

        whisper_cli = tmp_path / "whisper-cli.exe"
        whisper_cli.write_bytes(b"x")
        with (
            patch("doggies.services.systap._require_model"),
            patch.object(systap_mod.platform, "system", return_value="Windows"),
            patch.object(systap_mod, "require_whisper_binary", return_value=whisper_cli),
            patch("doggies.services.systap.asyncio.create_subprocess_exec", new=AsyncMock()) as exec_mock,
        ):
            await _start_systap_process(stt_backend="whisper", source="system", language="ja")

        args = list(exec_mock.call_args.args)
        assert args[args.index("--whisper-cli") + 1] == str(whisper_cli)

    async def test_no_whisper_cli_arg_on_macos(self, tmp_path):
        """#1478: macOS ビルドは自分で PATH を引くので引数を足さない（回帰ガード）。 # [LOGIC]"""
        from doggies.services import systap as systap_mod
        from doggies.services.systap import _start_systap_process

        with (
            patch("doggies.services.systap._require_model"),
            patch.object(systap_mod.platform, "system", return_value="Darwin"),
            patch("doggies.services.systap.asyncio.create_subprocess_exec", new=AsyncMock()) as exec_mock,
        ):
            await _start_systap_process(stt_backend="whisper", source="system", language="ja")

        assert "--whisper-cli" not in list(exec_mock.call_args.args)

    async def test_missing_whisper_cli_raises_before_spawn(self, tmp_path):
        """#1478: 未取得なら subprocess を起こす前に取得導線つきで送出する。 # [LOGIC]"""
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.services import systap as systap_mod
        from doggies.services.systap import _start_systap_process

        with (
            patch("doggies.services.systap._require_model"),
            patch.object(systap_mod.platform, "system", return_value="Windows"),
            patch.object(
                systap_mod,
                "require_whisper_binary",
                side_effect=AudioSourceUnavailable("音声認識バイナリ whisper-cli が見つかりません。"),
            ),
            patch(
                "doggies.services.systap.asyncio.create_subprocess_exec",
                new=AsyncMock(side_effect=AssertionError("subprocess must not start")),
            ),
        ):
            with pytest.raises(AudioSourceUnavailable) as exc_info:
                await _start_systap_process(stt_backend="whisper", source="system", language="ja")
        assert "whisper-cli" in exc_info.value.message
