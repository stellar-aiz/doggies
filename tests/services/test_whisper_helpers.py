"""Characterization tests for whisper.py helper functions.

Tests pure functions for transcript filtering:
- clean_line: ANSI escape removal
- is_debug_line: whisper debug output detection
- is_noise: noise phrase filtering
- _should_skip: combined skip decision
- _signal_ready: ready event signaling
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from doggies.models.whisper import MODELS
from doggies.services.whisper import (
    _should_skip,
    _signal_ready,
    clean_line,
    dedup_within_line,
    is_debug_line,
    is_noise,
)

#: 既定のモデルキー。``model_key=`` に直書きすると秘密情報の検査（gitleaks）が鍵の値と見なす。
_TURBO = "large-v3-turbo"


def _exe(name: str) -> str:
    """doggies が展開する実行ファイルの名前。Windows では ``.exe`` が付く（``find_whisper_binary``）。"""
    return f"{name}.exe" if sys.platform == "win32" else name


# ============================================================================
# clean_line — ANSI escape removal
# ============================================================================


class TestCleanLine:
    def test_strips_ansi_codes(self):
        assert clean_line("\033[32mhello\033[0m") == "hello"

    def test_strips_whitespace(self):
        assert clean_line("  hello  ") == "hello"

    def test_plain_text_unchanged(self):
        assert clean_line("normal text") == "normal text"

    def test_empty_string(self):
        assert clean_line("") == ""


# ============================================================================
# is_debug_line — whisper debug output detection
# ============================================================================


class TestIsDebugLine:
    def test_ggml_prefix(self):
        assert is_debug_line("ggml_init: allocated 256 MB") is True

    def test_whisper_prefix(self):
        assert is_debug_line("whisper_init_state: loading model") is True

    def test_load_backend_prefix(self):
        assert is_debug_line("load_backend: using CUDA") is True

    def test_init_prefix(self):
        assert is_debug_line("init: processing audio") is True

    def test_normal_text(self):
        assert is_debug_line("おはようございます") is False


# ============================================================================
# is_noise — noise phrase filtering
# ============================================================================


class TestIsNoise:
    def test_parenthesized_noise(self):
        assert is_noise("(音楽)") is True

    def test_bracketed_noise(self):
        assert is_noise("[BLANK_AUDIO]") is True

    def test_thank_you_pattern(self):
        assert is_noise("ご視聴ありがとう") is True

    def test_subtitle_pattern(self):
        assert is_noise("字幕をオンにしてください") is True

    def test_short_text(self):
        assert is_noise("あ") is True
        assert is_noise("ab") is True
        assert is_noise("abc") is True

    def test_normal_speech(self):
        assert is_noise("今日の議題について話しましょう") is False

    def test_four_char_text_is_not_noise(self):
        assert is_noise("四文字だ") is False

    # ------------------------------------------------------------------
    # Silence-hallucination filler filtering (#306)
    #
    # Whisper hallucinates filler-only utterances during silence. Short
    # ones (≤3 chars) are caught by the length filter; the cases below
    # are 4+ chars that escape it, plus regression coverage that real
    # speech containing the same morphemes is NOT misclassified.
    # ------------------------------------------------------------------

    def test_short_filler_caught_by_length(self):
        # Issue #306 acceptance: these must all return True. They already
        # pass via len <= 3, but lock that in so a future relaxation of
        # the length threshold doesn't silently break filler filtering.
        assert is_noise("ごめん") is True
        assert is_noise("うん") is True
        assert is_noise("えっと") is True
        assert is_noise("はい") is True

    def test_long_filler_only_lines(self):
        assert is_noise("うんうん") is True
        assert is_noise("ええと") is True
        assert is_noise("ごめんね") is True
        assert is_noise("ごめんなさい") is True
        assert is_noise("そうそう") is True
        assert is_noise("なるほど") is True

    def test_filler_with_trailing_punctuation(self):
        assert is_noise("ごめんなさい。") is True
        assert is_noise("うんうん、") is True
        assert is_noise("なるほど！") is True

    def test_real_speech_with_filler_morpheme_is_not_noise(self):
        """Issue #306 acceptance: substrings inside real utterances must
        not be misclassified as filler."""
        assert is_noise("ごめんなさい、遅れます") is False
        assert is_noise("うんと、こうしましょう") is False
        assert is_noise("なるほどそういうことですか") is False

    # ------------------------------------------------------------------
    # Whitespace-joined filler hallucination (#453)
    #
    # whisper-stream concatenates several hallucinated fillers into one
    # line during silence ("ごめん はい"). Each token would be caught by
    # the length filter on its own, but the joined line is 4+ chars and
    # escapes it — so filler filtering is applied token-wise.
    # ------------------------------------------------------------------

    def test_whitespace_joined_filler_line_is_noise(self):
        """Issue #453 acceptance: every reported joined-filler line must
        be classified as noise."""
        assert is_noise("ごめん はい") is True
        assert is_noise("ごちそう ごめん") is True
        assert is_noise("はい ごめん") is True
        assert is_noise("ごちそう はい") is True

    def test_filler_token_mixed_with_real_speech_is_not_noise(self):
        """Issue #453 acceptance: a line with at least one non-filler
        token is real speech and must not be dropped."""
        assert is_noise("はい わかりました") is False


# ============================================================================
# dedup_within_line — collapse consecutive near-duplicate whitespace tokens
# observed in whisper-stream sliding-window output (#305)
# ============================================================================


class TestDedupWithinLine:
    # ---- Issue #305 acceptance: explicit examples from the transcript ----

    def test_exact_duplicate_collapsed(self):
        assert dedup_within_line("了解です 了解です") == "了解です"

    def test_prefix_repeat_collapsed_keeps_longer(self):
        assert dedup_within_line("合計の 合計の例えば3回リターン") == "合計の例えば3回リターン"

    def test_long_prefix_repeat_collapsed_keeps_longer(self):
        # Real example from the transcript.
        original = "5分は入力できたということですね 5分は入力できたということですねドライブ開始にします"
        expected = "5分は入力できたということですねドライブ開始にします"
        assert dedup_within_line(original) == expected

    def test_near_duplicate_with_punctuation_hedge_collapsed(self):
        # Whisper hedged between "なの?" and "なのか" — same utterance.
        original = "違うかLGってロングなの? 違うかLGってロングなのか"
        result = dedup_within_line(original)
        # Either variant is acceptable; the only requirement is that the
        # phrase appears exactly once.
        assert result.count("違うかLGってロングな") == 1
        assert result in {
            "違うかLGってロングなの?",
            "違うかLGってロングなのか",
        }

    # ---- Negative cases: do NOT collapse genuinely different tokens ----

    def test_unique_line_unchanged(self):
        assert dedup_within_line("今日は晴れです") == "今日は晴れです"

    def test_two_different_phrases_unchanged(self):
        # Different real utterances must not be misclassified as a duplicate.
        line = "今日は晴れです 明日は雨です"
        assert dedup_within_line(line) == line

    def test_short_shared_prefix_not_collapsed(self):
        # "明日は晴れ" vs "明日は雨" share only 60% prefix — different content.
        line = "明日は晴れ 明日は雨"
        assert dedup_within_line(line) == line

    # ---- Edge cases ----

    def test_empty_string(self):
        assert dedup_within_line("") == ""

    def test_single_token(self):
        assert dedup_within_line("一語のみ") == "一語のみ"

    def test_three_consecutive_duplicates_collapsed(self):
        assert dedup_within_line("了解です 了解です 了解です") == "了解です"


# ============================================================================
# _should_skip — combined skip decision
# ============================================================================


class TestShouldSkip:
    def test_empty_line_skips(self):
        assert _should_skip("", "prev") is True

    def test_debug_line_skips(self):
        assert _should_skip("ggml_init: allocating", "prev") is True

    def test_noise_skips(self):
        assert _should_skip("(音楽)", "prev") is True

    def test_duplicate_skips(self):
        assert _should_skip("same text", "same text") is True

    def test_normal_text_does_not_skip(self):
        assert _should_skip("新しい発言です", "前の発言") is False


# ============================================================================
# _signal_ready — ready event signaling
# ============================================================================


class TestSignalReady:
    def test_sets_event_when_not_set(self):
        event = asyncio.Event()
        _signal_ready(event)
        assert event.is_set()

    def test_idempotent_when_already_set(self):
        event = asyncio.Event()
        event.set()
        _signal_ready(event)  # should not raise
        assert event.is_set()

    def test_noop_when_none(self):
        _signal_ready(None)  # should not raise


class TestStartWhisperProcessModelResolution:
    """AC-4: whisper-stream の --model が `--language` 解決結果を指す（#860）。"""

    async def test_model_arg_language_resolved(self):
        from unittest.mock import AsyncMock, patch

        from doggies.models.settings import Settings
        from doggies.models.transcription import model_dir
        from doggies.models.whisper import MODELS, WhisperConfig
        from doggies.services import whisper as whisper_svc

        cfg = Settings(whisper=WhisperConfig(model={"ja": "kotoba-v2", "en": "large-v3-turbo"}))
        with (
            patch.object(Settings, "load_user", return_value=cfg),
            # preflight（バイナリ/モデル存在確認, #799/#898）は本テストの関心外なので no-op 化する。
            patch("doggies.services.whisper._preflight") as preflight,
            patch("doggies.services.whisper.asyncio.create_subprocess_exec", new=AsyncMock()) as exec_mock,
        ):
            await whisper_svc._start_whisper_process(language="en")

        preflight.assert_called_once_with(
            cfg.whisper.model_path("en"),
            MODELS["large-v3-turbo"],
            language="en",
            model_key=_TURBO,
        )
        args = list(exec_mock.call_args.args)
        assert args[args.index("--model") + 1] == str(model_dir() / MODELS["large-v3-turbo"].file)
        assert args[args.index("--language") + 1] == "en"


# ============================================================================
# _preflight — STT 依存欠落の起動前ガード（#799 / #898）
# ============================================================================


class TestPreflight:
    """``_preflight`` が whisper-stream バイナリ / ggml モデルの欠落を、source-neutral な
    ``AudioSourceUnavailable`` に「原因＋取得導線」付きで変換することを検証する。"""

    @pytest.mark.skipif(sys.platform == "win32", reason="brew の案内は Windows 以外でだけ出す")
    def test_missing_binary_raises_with_brew_hint(self, tmp_path):
        """#898-AC1: whisper-stream が PATH に無いとき、brew 導線つきで送出する。 # [LOGIC]"""
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.services.whisper import _preflight

        with (
            patch("doggies.services.whisper.shutil.which", return_value=None),
            # 探索先を tmp に固定する。実 HOME を見ると、whisper.cpp を入れている
            # 開発機だけで結果が変わる（#1549）。
            patch("doggies.services.whisper.whisper_bin_dir", return_value=tmp_path),
        ):
            with pytest.raises(AudioSourceUnavailable) as exc_info:
                _preflight(tmp_path / "ggml-x.bin", MODELS["kotoba-v2"], language="ja", model_key="kotoba-v2")
        msg = exc_info.value.message
        assert "whisper-stream" in msg
        assert "brew install whisper-cpp" in msg
        # バイナリ欠落が先に弾かれる＝モデルパスは message に現れない（順序の固定）。
        assert "ggml-x.bin" not in msg

    def test_missing_model_raises_with_deps_ensure_hint(self, tmp_path):
        """#799-AC1: バイナリは有るがモデル未DLのとき、取得導線つきで送出する。 # [LOGIC]"""
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.services.whisper import _preflight

        missing_model = tmp_path / "ggml-kotoba-whisper-v2.0.bin"  # 存在しない
        with patch("doggies.services.whisper.shutil.which", return_value="/opt/homebrew/bin/whisper-stream"):
            with pytest.raises(AudioSourceUnavailable) as exc_info:
                _preflight(missing_model, MODELS["kotoba-v2-full"], language="ja", model_key="kotoba-v2-full")
        msg = exc_info.value.message
        assert "Kotoba-Whisper V2.0" in msg
        assert str(missing_model) in msg
        assert "doggies deps ensure --stt-models" in msg

    def test_both_present_no_raise(self, tmp_path, write_ggml_model):
        """#799-AC2: バイナリ・モデルとも揃っていれば例外なし（従来どおり起動が進む = 回帰なし）。 # [LOGIC]"""
        from doggies.services.whisper import _preflight

        model = MODELS["kotoba-v2"]
        present_model = write_ggml_model(tmp_path / model.file, model.size)
        with patch("doggies.services.whisper.shutil.which", return_value="/opt/homebrew/bin/whisper-stream"):
            _preflight(present_model, model, language="ja", model_key="kotoba-v2")  # should not raise


class TestRequireModel:
    """``_require_model`` はモデル存在 check 単体の共有 seam（_preflight / systap の 2 呼び出し元）。

    whisper-stream バイナリの有無には関与しない（systap 経路では Swift binary が内包するため）。
    """

    def test_missing_model_raises_with_deps_ensure_hint(self, tmp_path):
        """#901-AC1: モデル未DLなら取得導線つきで送出する。 # [LOGIC]"""
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.services.whisper import _require_model

        missing_model = tmp_path / "ggml-missing.bin"  # 存在しない
        with pytest.raises(AudioSourceUnavailable) as exc_info:
            _require_model(missing_model, MODELS["kotoba-v2-full"], language="ja", model_key="kotoba-v2-full")
        msg = exc_info.value.message
        assert "Kotoba-Whisper V2.0" in msg
        assert str(missing_model) in msg
        assert "doggies deps ensure --stt-models" in msg

    def test_present_model_no_raise(self, tmp_path, write_ggml_model):
        """#901-AC2: モデルが在れば例外なし（バイナリ有無は問わない）。 # [LOGIC]"""
        from doggies.services.whisper import _require_model

        model = MODELS["kotoba-v2"]
        present_model = write_ggml_model(tmp_path / model.file, model.size)
        _require_model(present_model, model, language="ja", model_key="kotoba-v2")  # should not raise

    def test_unknown_language_fallback_explains_resolution_and_download_path(self, tmp_path):
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.services.whisper import _require_model

        model = MODELS["large-v3-turbo"]
        with pytest.raises(AudioSourceUnavailable) as exc_info:
            _require_model(tmp_path / model.file, model, language="de", model_key=_TURBO)
        msg = exc_info.value.message
        assert "解決言語: de" in msg
        assert "モデルキー: large-v3-turbo" in msg
        assert "状態: missing" in msg
        assert 'whisper.model に {"de": "large-v3-turbo"}' in msg
        assert "doggies deps ensure --stt-models" in msg

    def test_truncated_model_raises_as_corrupted(self, tmp_path, write_ggml_model):
        """#1755-AC2: 途中で切れたファイルは「壊れている」旨＋取り直し導線で送出する。 # [LOGIC]"""
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.services.whisper import _require_model

        # 報告された実機の状態（1,624,555,275 B のうち 587,456,512 B だけが書かれていた）。
        model = MODELS["large-v3-turbo"]
        truncated = write_ggml_model(tmp_path / model.file, 587_456_512)
        with pytest.raises(AudioSourceUnavailable) as exc_info:
            _require_model(truncated, model, language="en", model_key=_TURBO)
        msg = exc_info.value.message
        assert "壊れています" in msg
        assert "途中で切れています" in msg
        assert "doggies deps ensure --stt-models" in msg
        assert str(truncated) in msg
        assert f"{model.size:,}" in msg  # 期待サイズと実サイズを併記する
        assert "587,456,512" in msg
        assert "未ダウンロード" not in msg  # 欠落と混同させない


class TestPreflightFile:
    def test_unknown_language_fallback_keeps_resolution_context(self, tmp_path):
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.models.settings import Settings
        from doggies.services.whisper import preflight_file

        with (
            patch.object(Settings, "load_user", return_value=Settings()),
            patch("doggies.services.whisper.require_whisper_binary", return_value=tmp_path / "whisper-cli"),
            patch("doggies.models.transcription.model_dir", return_value=tmp_path),
        ):
            with pytest.raises(AudioSourceUnavailable) as exc_info:
                preflight_file("de")
        msg = exc_info.value.message
        assert "解決言語: de" in msg
        assert "モデルキー: large-v3-turbo" in msg
        assert "状態: missing" in msg
        assert 'whisper.model に {"de": "large-v3-turbo"}' in msg
        assert "doggies deps ensure --stt-models" in msg


# ============================================================================
# find_whisper_binary / whisper_setup_hint — Windows の取得導線（#1478）
# ============================================================================


class TestFindWhisperBinary:
    """PATH を先に見て、無ければ doggies が展開する bin ディレクトリを見る。"""

    def test_path_wins_over_the_managed_dir(self):
        """ユーザーが入れたものを常に優先する（doggies の展開物で上書きしない）。 # [LOGIC]"""
        from doggies.services.whisper import find_whisper_binary

        with patch("doggies.services.whisper.shutil.which", return_value="/opt/homebrew/bin/whisper-cli"):
            assert find_whisper_binary("whisper-cli") == Path("/opt/homebrew/bin/whisper-cli")

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows に実行ビットは無い")
    def test_rejects_a_file_without_the_execute_bit(self, tmp_path):
        """#1549-AC9: 実行できないファイルを「見つかった」と言うと、spawn まで進んで
        生の PermissionError になる。``shutil.which`` と同じ基準で弾く。 # [LOGIC]"""
        from doggies.services import whisper as whisper_mod

        binary = tmp_path / "whisper-stream"
        binary.write_bytes(b"x")
        binary.chmod(0o644)
        with (
            patch("doggies.services.whisper.shutil.which", return_value=None),
            patch.object(whisper_mod, "whisper_bin_dir", return_value=tmp_path),
        ):
            assert whisper_mod.find_whisper_binary("whisper-stream") is None
            binary.chmod(0o755)
            assert whisper_mod.find_whisper_binary("whisper-stream") == binary

    def test_falls_back_to_the_managed_dir(self, tmp_path):
        """#1478-AC6: PATH に無くても shepherd setup の展開先にあれば見つかる。 # [LOGIC]"""
        from doggies.services import whisper as whisper_mod

        binary = tmp_path / _exe("whisper-stream")
        binary.write_bytes(b"x")
        binary.chmod(0o755)
        with (
            patch("doggies.services.whisper.shutil.which", return_value=None),
            patch.object(whisper_mod, "whisper_bin_dir", return_value=tmp_path),
        ):
            assert whisper_mod.find_whisper_binary("whisper-stream") == binary

    def test_windows_appends_exe_in_the_managed_dir(self, tmp_path):
        """#1478: 展開物は .exe 名。PATH 経由と違い自前で補完する必要がある。 # [LOGIC]"""
        from doggies.services import whisper as whisper_mod

        binary = tmp_path / "whisper-cli.exe"
        binary.write_bytes(b"x")
        binary.chmod(0o755)
        with (
            patch("doggies.services.whisper.shutil.which", return_value=None),
            patch.object(whisper_mod.sys, "platform", "win32"),
            patch.object(whisper_mod, "whisper_bin_dir", return_value=tmp_path),
        ):
            assert whisper_mod.find_whisper_binary("whisper-cli") == binary

    def test_none_when_nowhere(self, tmp_path):
        from doggies.services import whisper as whisper_mod

        with (
            patch("doggies.services.whisper.shutil.which", return_value=None),
            patch.object(whisper_mod, "whisper_bin_dir", return_value=tmp_path),
        ):
            assert whisper_mod.find_whisper_binary("whisper-stream") is None


class TestWhisperSetupHint:
    def test_windows_hint_avoids_brew(self):
        """#1478-AC6: Windows に brew は無い。shepherd setup を案内する。 # [LOGIC]"""
        from doggies.services import whisper as whisper_mod

        with patch.object(whisper_mod.sys, "platform", "win32"):
            hint = whisper_mod.whisper_setup_hint()
        assert "doggies shepherd setup" in hint
        assert "brew" not in hint

    def test_macos_hint_keeps_brew(self):
        """既存の macOS 導線は変えない（回帰ガード）。 # [LOGIC]"""
        from doggies.services import whisper as whisper_mod

        with patch.object(whisper_mod.sys, "platform", "darwin"):  # noqa: SIM117
            assert "brew install whisper-cpp" in whisper_mod.whisper_setup_hint()


class TestPreflightWindowsHint:
    def test_missing_binary_on_windows_points_at_shepherd_setup(self, tmp_path):
        """#1478-AC6: 実行時 preflight も Windows では brew を出さない。 # [LOGIC]"""
        import pytest

        from doggies.domain.shepherd.ports import AudioSourceUnavailable
        from doggies.services import whisper as whisper_mod

        with (
            patch("doggies.services.whisper.shutil.which", return_value=None),
            patch.object(whisper_mod.sys, "platform", "win32"),
            patch.object(whisper_mod, "whisper_bin_dir", return_value=tmp_path),
        ):
            with pytest.raises(AudioSourceUnavailable) as exc_info:
                whisper_mod._preflight(
                    tmp_path / "ggml-x.bin", MODELS["kotoba-v2"], language="ja", model_key="kotoba-v2"
                )
        msg = exc_info.value.message
        assert "doggies shepherd setup" in msg
        assert "brew" not in msg

    def test_returns_the_resolved_binary(self, tmp_path, write_ggml_model):
        """#1478: PATH 外の実行ファイルでも起動できるよう、解決結果を返す。 # [LOGIC]"""
        from doggies.services import whisper as whisper_mod

        binary = tmp_path / _exe("whisper-stream")
        binary.write_bytes(b"x")
        binary.chmod(0o755)
        model = MODELS["kotoba-v2"]
        model_path = write_ggml_model(tmp_path / model.file, model.size)
        with (
            patch("doggies.services.whisper.shutil.which", return_value=None),
            patch.object(whisper_mod, "whisper_bin_dir", return_value=tmp_path),
        ):
            assert whisper_mod._preflight(model_path, model, language="ja", model_key="kotoba-v2") == binary
