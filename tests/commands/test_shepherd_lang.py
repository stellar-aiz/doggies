"""``shepherd listen`` / ``shepherd join`` の ``--lang`` フラグ配線テスト (#753)。

#1943 で confined worker（バックヤードチャット）への配線も本ファイルで見る。

言語が CLI から各 STT エンジンへ届くこと（whisper-stream / doggies-systap whisper・
native / faster-whisper / SpeechAnalyzer / container bridge）と、ISO 639-1 → BCP-47
正規化を検証する。未指定時は従来どおり ``ja`` / ``ja-JP`` に保たれること（後方互換）も含む。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from doggies.commands.shepherd import adapters, container, listen
from doggies.domain.shepherd.types import (
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    ListenSessionConfig,
    to_bcp47,
)
from doggies.services import systap, whisper


def _arg_after(args: tuple, flag: str) -> str:
    """``args`` 中の ``flag`` の次要素を返す。"""
    seq = list(args)
    return seq[seq.index(flag) + 1]


# ---------------------------------------------------------------------------
# AC-8: ISO 639-1 → BCP-47 正規化ヘルパ
# ---------------------------------------------------------------------------


class TestToBcp47:
    def test_ja_to_ja_jp(self):
        assert to_bcp47("ja") == "ja-JP"

    def test_en_to_en_us(self):
        assert to_bcp47("en") == "en-US"

    def test_unknown_passthrough(self):
        # マップ外コードはそのまま返す（受理値は Choice で縛られている前提）
        assert to_bcp47("fr") == "fr"

    def test_default_language_is_ja(self):
        assert DEFAULT_LANGUAGE == "ja"
        assert "ja" in SUPPORTED_LANGUAGES and "en" in SUPPORTED_LANGUAGES


# ---------------------------------------------------------------------------
# AC-2 / AC-3 / AC-7: whisper-stream / doggies-systap subprocess の --language
# ---------------------------------------------------------------------------


class TestSubprocessLanguageArgs:
    async def test_whisper_stream_passes_language(self):
        captured: dict = {}

        async def fake_exec(*args, **kwargs):
            captured["args"] = args
            return MagicMock()

        with (
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
            # preflight（バイナリ/モデル存在確認, #799/#898）は --language 配線の関心外だが、
            # 解決したパスが argv[0] になるので戻り値は本物のパスにしておく（#1549）。
            patch("doggies.services.whisper._preflight", return_value=Path("/usr/local/bin/whisper-stream")),
        ):
            await whisper._start_whisper_process(language="en")
        assert _arg_after(captured["args"], "--language") == "en"

    async def test_whisper_stream_spawns_the_resolved_binary(self):
        """#1549: argv[0] は ``_preflight`` が解決したパス。PATH 外の実行ファイル
        （Windows の doggies 管理ディレクトリ）でも起動できる必要がある。 # [LOGIC]"""
        captured: dict = {}

        async def fake_exec(*args, **kwargs):
            captured["args"] = args
            return MagicMock()

        resolved = Path("/opt/whisper/bin/whisper-stream")
        with (
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
            patch("doggies.services.whisper._preflight", return_value=resolved),
        ):
            await whisper._start_whisper_process()
        assert captured["args"][0] == str(resolved)

    async def test_whisper_stream_default_is_ja(self):
        captured: dict = {}

        async def fake_exec(*args, **kwargs):
            captured["args"] = args
            return MagicMock()

        with (
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
            patch("doggies.services.whisper._preflight", return_value=Path("/usr/local/bin/whisper-stream")),
        ):
            await whisper._start_whisper_process()
        assert _arg_after(captured["args"], "--language") == "ja"

    async def test_systap_whisper_backend_passes_language(self):
        captured: dict = {}

        async def fake_exec(*args, **kwargs):
            captured["args"] = args
            return MagicMock()

        with (
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
            patch("doggies.services.systap.binary_path", return_value=Path("/x/doggies-systap")),
            # preflight（モデル存在確認, #901）は --language 配線の関心外なので no-op 化する。
            patch("doggies.services.systap._require_model"),
            # Windows だけが whisper-cli の場所を引く。手元に whisper-cli が無くても落ちないよう差し替える。
            patch("doggies.services.systap.require_whisper_binary", return_value=Path("whisper-cli")),
        ):
            await systap._start_systap_process(stt_backend="whisper", language="en")
        assert _arg_after(captured["args"], "--language") == "en"

    async def test_systap_native_backend_passes_language(self):
        captured: dict = {}

        async def fake_exec(*args, **kwargs):
            captured["args"] = args
            return MagicMock()

        with (
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
            patch("doggies.services.systap.binary_path", return_value=Path("/x/doggies-systap")),
        ):
            await systap._start_systap_process(stt_backend="native", source="mic", language="en")
        assert _arg_after(captured["args"], "--language") == "en"

    async def test_systap_default_is_ja(self):
        captured: dict = {}

        async def fake_exec(*args, **kwargs):
            captured["args"] = args
            return MagicMock()

        with (
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
            patch("doggies.services.systap.binary_path", return_value=Path("/x/doggies-systap")),
        ):
            await systap._start_systap_process(stt_backend="native", language="ja")
        assert _arg_after(captured["args"], "--language") == "ja"


# ---------------------------------------------------------------------------
# AC-2 / AC-4 / AC-5 / AC-7: build_audio_source が language を各エンジンへ伝搬
# ---------------------------------------------------------------------------


class TestBuildAudioSourceLanguage:
    def test_local_mic_source_carries_language(self):
        # listen 経路 (join_url=None)
        src = adapters.build_audio_source(join_url=None, stt_backend="whisper", language="en")
        assert isinstance(src, adapters.LocalMicSource)
        assert src._language == "en"

    def test_local_mic_source_default_ja(self):
        src = adapters.build_audio_source(join_url=None, stt_backend="whisper")
        assert src._language == "ja"

    def test_join_pipeline_carries_language(self, monkeypatch):
        # 会議中は録音だけ（#3185）。言語は録音の経路に渡るだけで、エンジンは選ばない。
        monkeypatch.delenv("PULSE_SINK", raising=False)
        src = adapters.build_audio_source("https://zoom.us/j/1", None, language="en")
        assert isinstance(src, adapters.AudioPipeline)
        assert src._language == "en"


# ---------------------------------------------------------------------------
# AC-6: container join — docker へ --lang、host bridge へ正規化済み --locale
# ---------------------------------------------------------------------------


class TestContainerLanguage:
    def test_docker_command_includes_lang(self):
        cmd = container._docker_command(
            "doggies-shepherd:latest",
            Path("/proj"),
            "https://zoom.us/j/123",
            backend_name="claude",
            bridge=True,
            name="doggies-shepherd-test",
            session_ts="20260101-120000",
            language="en",
        )
        assert _arg_after(tuple(cmd), "--lang") == "en"

    def test_docker_command_default_lang_ja(self):
        cmd = container._docker_command(
            "doggies-shepherd:latest",
            Path("/proj"),
            "https://zoom.us/j/123",
            backend_name="claude",
            bridge=False,
            name="doggies-shepherd-test",
            session_ts="20260101-120000",
        )
        assert _arg_after(tuple(cmd), "--lang") == "ja"

    def test_run_container_join_bridges_with_normalized_locale(self, monkeypatch, tmp_path):
        """run_container_join(language="en") は host doggies-speech を en-US で bridge する。"""
        monkeypatch.setattr(container, "_ensure_docker", lambda image: None)
        monkeypatch.setattr("doggies.services.speech_analyzer.find_binary", lambda: Path("/x/doggies-speech"))
        seen: dict = {}

        async def fake_bridged(docker_cmd, speech_bin, container_name, **kwargs):
            # host の doggies-speech へは _run_join_with_broker が to_bcp47 で locale 化して渡す。
            seen["locale"] = to_bcp47(kwargs["language"])
            seen["docker_cmd"] = docker_cmd
            return 0, SimpleNamespace(config=object())

        monkeypatch.setattr(container, "_run_join_with_broker", fake_bridged)
        with patch("doggies.commands.shepherd.post_meeting._run_post_meeting_confined", new_callable=AsyncMock):
            container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", language="en")
        assert seen["locale"] == "en-US"
        # コンテナ内 join にも --lang en が渡る（faster-whisper フォールバック用）
        assert _arg_after(tuple(seen["docker_cmd"]), "--lang") == "en"


# ---------------------------------------------------------------------------
# #1943: --lang を confined worker まで届ける（会議中の助言の stage は #3185 で無くなった）
# ---------------------------------------------------------------------------


class TestWorkerLanguageWiring:
    """会議言語が confined worker まで届くこと（#1943）。"""

    def test_worker_argv_carries_lang(self):
        argv = listen._container_listen_worker_argv(session_ts="20260101-120000", backend_name="claude", language="en")
        assert _arg_after(tuple(argv), "--lang") == "en"

    def test_worker_argv_defaults_to_ja(self):
        argv = listen._container_listen_worker_argv(session_ts="20260101-120000", backend_name="claude")
        assert _arg_after(tuple(argv), "--lang") == DEFAULT_LANGUAGE

    def test_run_listen_worker_puts_language_on_config(self, monkeypatch, tmp_path):
        seen: dict = {}

        async def fake_worker(config, **kwargs):
            seen["language"] = config.language

        monkeypatch.setattr(listen, "_listen_worker", fake_worker)
        monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
        monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)
        listen.run_listen_worker(str(tmp_path), session_ts="20260101-120000", language="en")
        assert seen["language"] == "en"

    def test_runtime_exposes_language(self):
        config = ListenSessionConfig(abs_dir=Path("/proj"), language="en")
        runtime = adapters.CliShepherdRuntime(
            config=config,
            audio_source=None,  # type: ignore[arg-type]
            system_audio=None,
            gateway=None,  # type: ignore[arg-type]
            transcript=None,  # type: ignore[arg-type]
        )
        assert runtime.language == "en"
