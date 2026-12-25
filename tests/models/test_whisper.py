"""Tests for models/whisper.py（WhisperConfig と whisper.cpp の固定）。

モデルの宣言の大きさと取得状態のテストもここにある（宣言は #3191 で models/transcription.py へ移った）。
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from doggies.models.settings import Settings
from doggies.models.transcription import MODELS, ModelState, model_state
from doggies.models.whisper import FALLBACK_MODEL, LANGUAGE_DEFAULT_MODELS, MODEL_KEYS, WhisperConfig
from doggies.paths import user_config_dir


class TestModelCatalogSizes:
    """catalog に pin した期待バイトサイズ（#1755）。

    HuggingFace の API（``?blobs=true`` の ``siblings[].size``）から採取した実配布物の
    サイズ。ネットワークに出ずに固定するため、期待値をテスト側にも持って突き合わせる
    （catalog の値が編集で崩れたらここで落ちる）。実配布物との一致は、採取時
    （2026-08-13）の API 実測と Issue #1755 の実機実測が根拠。
    """

    EXPECTED = {
        "kotoba-v2": 537_819_875,
        "kotoba-v2-full": 1_519_521_155,
        "large-v3-turbo": 1_624_555_275,
        "small": 487_601_967,
        "medium": 1_533_763_059,
        "medium-q5_0": 539_212_467,  # 2026-11-04 の API 実測（#2993）
        "large-v3": 3_095_033_483,
        "haas-ja-v1.5-int8-config.json": 829,
        "haas-ja-v1.5-int8-decoder_joint.onnx": 7893705,
        "haas-ja-v1.5-int8-decoder_step.onnx": 25046229,
        "haas-ja-v1.5-int8": 1046376,
        "haas-ja-v1.5-int8-encoder_weights.bin": 655100928,
        "haas-ja-v1.5-int8-mel_filterbank.f32": 131584,
        "haas-ja-v1.5-int8-mel_window.f32": 1600,
        "haas-ja-v1.5-int8-tokenizer.json": 405686,
        "haas-ja-v1.5-int8-vocab.json": 23661,
        "parakeet-tdt-0.6b-v2-int8-config.json": 221,
        "parakeet-tdt-0.6b-v2-int8-decoder_joint-model.int8.onnx": 9716793,
        "parakeet-tdt-0.6b-v2-int8": 636386400,
        "parakeet-tdt-0.6b-v2-int8-vocab.txt": 9384,
    }

    def test_every_catalog_entry_pins_its_size(self):
        """#1755-AC1: MODELS の全エントリが期待サイズを持つ。 # [LOGIC]"""
        assert {key: model.size for key, model in MODELS.items()} == self.EXPECTED

    def test_catalog_covers_all_model_keys(self):
        """MODEL_KEYS は whisper.cpp 用（ggml）のモデルと一致し、MODELS は size 漏れが無い。 # [LOGIC]

        標準モデル（onnx）は設定で選ぶモデルではないので MODEL_KEYS に入らない（#3172）。
        """
        assert set(MODEL_KEYS) == {key for key, model in MODELS.items() if model.format == "ggml"}
        assert set(MODELS) == set(self.EXPECTED)


class TestModelState:
    """「取得済み」を存在＋サイズ一致で判定する共有述語（#1755）。"""

    def test_missing_file(self, tmp_path):
        """#1755-AC2: ファイルが無ければ MISSING。 # [LOGIC]"""
        model = MODELS["large-v3-turbo"]
        assert model_state(model, tmp_path / model.file) is ModelState.MISSING

    def test_truncated_file(self, tmp_path, write_ggml_model):
        """#1755-AC2/AC-4: 途中で切れたファイルは INCOMPLETE（= 未取得と同じ扱いにできる）。 # [LOGIC]"""
        model = MODELS["large-v3-turbo"]
        path = write_ggml_model(tmp_path / model.file, 587_456_512)  # 報告された実機の状態
        assert model_state(model, path) is ModelState.INCOMPLETE

    def test_exact_size_is_ready(self, tmp_path, write_ggml_model):
        """#1755-AC3: サイズ一致なら READY（既存の冪等性を壊さない）。 # [LOGIC]"""
        model = MODELS["kotoba-v2"]
        path = write_ggml_model(tmp_path / model.file, model.size)
        assert model_state(model, path) is ModelState.READY

    def test_oversized_file_is_incomplete(self, tmp_path, write_ggml_model):
        """サイズが期待より大きい場合も不一致として弾く（別モデルの取り違え等）。 # [LOGIC]"""
        model = MODELS["kotoba-v2"]
        path = write_ggml_model(tmp_path / model.file, model.size + 1)
        assert model_state(model, path) is ModelState.INCOMPLETE


class TestWhisperConfigDefaults:
    def test_only_japanese_model_is_a_language_default(self):
        assert LANGUAGE_DEFAULT_MODELS == {"ja": "kotoba-v2"}

    def test_default_model_is_empty_map(self):
        """[LOGIC] #2086: 既定は空 map（＝言語別既定に委ねる）。str 形式は撤去した。"""
        assert WhisperConfig().model == {}

    def test_default_system_audio_true(self):
        cfg = WhisperConfig()
        assert cfg.system_audio is True


class TestResolveModelKey:
    """`--lang` に追従したモデル解決（#860, AC-1/2/3）。"""

    def test_dict_per_language_explicit(self):
        """AC-1: dict は当該言語キーを最優先で返す。"""
        cfg = WhisperConfig(model={"ja": "kotoba-v2", "en": "large-v3-turbo", "__default__": "large-v3-turbo"})
        assert cfg.resolve_model_key("en") == "large-v3-turbo"
        assert cfg.resolve_model_key("ja") == "kotoba-v2"

    def test_dict_falls_back_to_default_key(self):
        """AC-1: dict に当該言語キーが無ければ ``__default__`` を返す。"""
        cfg = WhisperConfig(model={"ja": "kotoba-v2", "__default__": "large-v3-turbo"})
        assert cfg.resolve_model_key("fr") == "large-v3-turbo"

    def test_empty_map_uses_language_default(self):
        """AC-2 / #2086: 空 map は LANGUAGE_DEFAULT_MODELS に解決される。

        かつて素の文字列（``"kotoba-v2-full"`` 等）も受けていたが、``resolve_model_key`` は
        その値を一度も見ていなかった（言語別既定に委ねる。#860）。「書けるが効かない」
        フィールドだったので #2086 で撤去し、読み取りは空 map に畳むようにした。
        """
        cfg = WhisperConfig()
        assert cfg.resolve_model_key("ja") == LANGUAGE_DEFAULT_MODELS["ja"] == "kotoba-v2"
        assert cfg.resolve_model_key("en") == FALLBACK_MODEL == "large-v3-turbo"

    def test_unset_uses_language_default(self):
        """未設定は日本語の言語別既定、それ以外は多言語 fallback へ解決される。"""
        cfg = WhisperConfig()
        assert cfg.resolve_model_key("en") == "large-v3-turbo"
        assert cfg.resolve_model_key("ja") == "kotoba-v2"

    def test_unknown_language_falls_back(self):
        """AC-3: dict にも __default__ にも LANGUAGE_DEFAULT_MODELS にも無い言語は FALLBACK_MODEL。"""
        cfg = WhisperConfig(model={"ja": "kotoba-v2"})
        assert cfg.resolve_model_key("xx") == FALLBACK_MODEL

    def test_fallback_model_remains_explicitly_selectable(self):
        assert "large-v3-turbo" in MODELS
        assert "large-v3-turbo" in MODEL_KEYS
        cfg = WhisperConfig(model={"de": "large-v3-turbo"})
        assert cfg.resolve_model_key("de") == "large-v3-turbo"
        assert cfg.model_path("de").name == MODELS["large-v3-turbo"].file

    def test_unknown_model_key_falls_back(self):
        """AC-3: typo 等で MODELS に無いキーに解決されたら FALLBACK_MODEL に丸める。"""
        cfg = WhisperConfig(model={"en": "nonexistent-model"})
        assert cfg.resolve_model_key("en") == FALLBACK_MODEL

    def test_model_path_is_language_aware(self):
        """model_path(language) が解決結果のモデルファイルを指す。"""
        cfg = WhisperConfig(model={"ja": "kotoba-v2", "en": "large-v3-turbo"})
        assert cfg.model_path("en").name == MODELS["large-v3-turbo"].file
        assert cfg.model_path("ja").name == MODELS["kotoba-v2"].file


class TestSettingsWhisperField:
    def test_from_dict_nested(self):
        data = {"whisper": {"model": {"__default__": "large-v3"}, "system_audio": False}}
        s = Settings.from_dict(data)
        assert s.whisper.model == {"__default__": "large-v3"}
        assert s.whisper.system_audio is False

    def test_from_dict_legacy_flat(self):
        """Legacy ~/.config/doggies/settings.json written by the old WhisperSettings."""
        data = {"model": {"__default__": "large-v3"}, "system_audio": False}
        s = Settings.from_dict(data)
        assert s.whisper.model == {"__default__": "large-v3"}
        assert s.whisper.system_audio is False

    def test_to_dict_omits_whisper_when_default(self):
        s = Settings()
        assert "whisper" not in s.to_dict()

    def test_to_dict_emits_nested_whisper(self):
        s = Settings(whisper=WhisperConfig(model={"__default__": "large-v3"}, system_audio=False))
        d = s.to_dict()
        assert d["whisper"] == {"model": {"__default__": "large-v3"}, "system_audio": False}

    def test_round_trip(self):
        s = Settings(whisper=WhisperConfig(model={"__default__": "large-v3"}, system_audio=False))
        restored = Settings.from_dict(json.loads(s.to_json()))
        assert restored.whisper.model == {"__default__": "large-v3"}
        assert restored.whisper.system_audio is False

    def test_dict_model_round_trip(self):
        """AC-1: language-map 形の model が JSON を round-trip しても dict のまま保たれる（#860）。"""
        model = {"ja": "kotoba-v2", "en": "large-v3-turbo", "__default__": "large-v3-turbo"}
        s = Settings(whisper=WhisperConfig(model=model))
        restored = Settings.from_dict(json.loads(s.to_json()))
        assert restored.whisper.model == model
        assert restored.whisper.resolve_model_key("en") == "large-v3-turbo"

    def test_legacy_str_config_is_read_then_dropped(self):
        """AC-5 / AC-5(#2086): 既存の素の文字列 config は parse エラーにならず、空 map に畳まれる。

        読める（壊れない）ことは #860 から変わらない。変わったのは**書き戻さない**こと ——
        値は元から無視されており、残しておくと「設定してあるのに効かない」状態が続く。
        """
        s = Settings.from_dict({"whisper": {"model": "kotoba-v2-full"}})
        assert s.whisper.model == {}
        assert s.whisper.resolve_model_key("en") == "large-v3-turbo"
        assert s.whisper.resolve_model_key("ja") == "kotoba-v2"
        assert "model" not in s.to_dict().get("whisper", {})


class TestSettingsMergeWhisper:
    def test_closer_non_default_wins(self):
        closer = Settings(whisper=WhisperConfig(model={"__default__": "large-v3"}))
        farther = Settings(whisper=WhisperConfig(model={"__default__": "small"}))
        merged = closer.merge(farther)
        assert merged.whisper.model == {"__default__": "large-v3"}

    def test_farther_wins_when_closer_is_default(self):
        closer = Settings()
        farther = Settings(whisper=WhisperConfig(model={"__default__": "small"}))
        merged = closer.merge(farther)
        assert merged.whisper.model == {"__default__": "small"}


class TestSettingsUserFile:
    def test_user_path_points_to_config_doggies(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        assert Settings.user_path() == user_config_dir(tmp_path) / "settings.json"

    def test_load_user_returns_defaults_when_missing(self, tmp_path):
        missing = tmp_path / "nope.json"
        s = Settings.load_user(path=missing)
        assert s.whisper == WhisperConfig()

    def test_load_user_reads_legacy_flat_file(self, tmp_path):
        p = tmp_path / "settings.json"
        p.write_text(json.dumps({"model": {"__default__": "large-v3"}, "system_audio": False}))
        s = Settings.load_user(path=p)
        assert s.whisper.model == {"__default__": "large-v3"}
        assert s.whisper.system_audio is False

    def test_save_user_writes_nested(self, tmp_path):
        p = tmp_path / "settings.json"
        s = Settings(whisper=WhisperConfig(model={"__default__": "large-v3"}, system_audio=False))
        s.save_user(path=p)
        data = json.loads(p.read_text())
        assert data["whisper"] == {"model": {"__default__": "large-v3"}, "system_audio": False}

    def test_save_then_load_round_trip(self, tmp_path):
        p = tmp_path / "settings.json"
        Settings(whisper=WhisperConfig(model={"ja": "small"})).save_user(path=p)
        loaded = Settings.load_user(path=p)
        assert loaded.whisper.model == {"ja": "small"}


# ============================================================================
# systap_binary_path / whisper_bin_dir — platform × frozen 解決（#1478）
# ============================================================================


class TestSystapBinaryPath:
    """1 つの役割に platform ごとの実体が 2 つあり、frozen かどうかで置き場も変わる。"""

    def test_macos_points_at_the_swift_app_bundle(self):
        """既存の macOS 解決は変わらない（回帰ガード）。 # [LOGIC]"""
        from doggies.models import whisper as whisper_mod

        with patch.object(whisper_mod.sys, "platform", "darwin"):
            p = whisper_mod.systap_binary_path()
        assert p.name == "doggies-systap"
        assert "swift" in p.parts
        assert ".build" in p.parts
        assert "release" in p.parts
        assert "doggies-systap.app" in p.parts

    def test_windows_prefers_the_bundled_binary(self, tmp_path):
        """#1478-AC2: 同梱物（PyInstaller が展開する vendor/）があればそれを使う。 # [LOGIC]"""
        from doggies.models import whisper as whisper_mod

        bundled = tmp_path / "vendor" / "doggies-systap" / "doggies-systap.exe"
        bundled.parent.mkdir(parents=True)
        bundled.write_bytes(b"x")
        with (
            patch.object(whisper_mod.sys, "platform", "win32"),
            patch.object(whisper_mod, "REPO_ROOT", tmp_path),
        ):
            assert whisper_mod.systap_binary_path() == bundled

    def test_windows_falls_back_to_a_local_cargo_build(self, tmp_path):
        """#1478: 同梱物が無い開発機では cargo build の成果物を指す。 # [LOGIC]"""
        from doggies.models import whisper as whisper_mod

        with (
            patch.object(whisper_mod.sys, "platform", "win32"),
            patch.object(whisper_mod, "REPO_ROOT", tmp_path),
        ):
            p = whisper_mod.systap_binary_path()
        assert p == tmp_path / "rust" / "doggies-systap" / "target" / "release" / "doggies-systap.exe"

    def test_swift_accessor_stays_on_the_swift_build_off_macos(self, tmp_path):
        """#1478: ``swift/`` の stale 判定は動作 OS に関わらず Swift 成果物を見る。 # [LOGIC]"""
        from doggies.models import whisper as whisper_mod

        with (
            patch.object(whisper_mod.sys, "platform", "win32"),
            patch.object(whisper_mod, "REPO_ROOT", tmp_path),
        ):
            p = whisper_mod.swift_systap_binary_path()
        assert "swift" in p.parts
        assert p.name == "doggies-systap"


class TestWhisperBinDir:
    def test_sits_next_to_the_legacy_model_dir(self):
        """実行ファイルの置き場は旧の whisper-cpp の下のまま（#1478）。モデルを移しても動かさない（#68）。 # [LOGIC]"""
        from doggies.models.transcription import legacy_model_dir
        from doggies.models.whisper import whisper_bin_dir

        assert whisper_bin_dir().parent == legacy_model_dir().parent
        assert whisper_bin_dir().name == "bin"
