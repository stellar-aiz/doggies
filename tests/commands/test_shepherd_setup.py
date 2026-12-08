"""``commands/shepherd/setup.py`` の unit test（#948）。

実ダウンロード（DL）は行わず、``Asset`` の ``is_ready``/``fetch`` を fake で
差し替えて、冪等性・イベント順序・中断再開の安全性・部分失敗時の継続を検証する。
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from rich.console import Console

from doggies.commands.deps.pack import run_pack
from doggies.commands.shepherd import setup as shepherd_setup_mod
from doggies.commands.shepherd.setup import (
    PROTOCOL_VERSION,
    AssetDownloadCompleted,
    AssetDownloadFailed,
    AssetDownloadStarted,
    AssetQueued,
    Asset,
    _echo,
    _run_assets,
    run_setup,
    stream_started_envelope,
    to_envelope,
    write_jsonl_line,
)


def _fake_asset(name: str, *, ready: bool, fetch_raises: Exception | None = None) -> Asset:
    return Asset(name=name, is_ready=lambda: ready, fetch=Mock(side_effect=fetch_raises))


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        (AssetDownloadCompleted(asset="asset-a"), "  [ok] asset-a\n"),
        (AssetDownloadFailed(asset="asset-b", error="取得失敗"), "  [x] asset-b: 取得失敗\n"),
    ],
)
def test_echo_preserves_result_marks(event, expected):
    """#3293 AC-1/2: 成否の印を Rich の書式タグとして消さずに表示する。"""
    out = io.StringIO()

    _echo(event, Console(file=out, highlight=False))

    assert out.getvalue() == expected


class TestRunAssetsIdempotency:
    def test_ready_asset_is_not_fetched(self):
        """AC-1: 取得済みアセット（is_ready=True）は fetch() を呼ばない。"""
        events: list = []
        asset = _fake_asset("ggml:kotoba-v2", ready=True)

        succeeded, failed = _run_assets([asset], events.append)

        assert succeeded == ["ggml:kotoba-v2"]
        assert failed == []
        asset.fetch.assert_not_called()
        assert [type(e) for e in events] == [AssetQueued]

    def test_not_ready_asset_is_fetched(self):
        """未取得アセット（is_ready=False）は fetch() を呼び、完了イベントを出す。"""
        events: list = []
        asset = _fake_asset("chromium", ready=False)

        succeeded, failed = _run_assets([asset], events.append)

        assert succeeded == ["chromium"]
        assert failed == []
        asset.fetch.assert_called_once()
        assert [type(e) for e in events] == [AssetQueued, AssetDownloadStarted, AssetDownloadCompleted]


class TestRunAssetsPartialFailure:
    def test_one_failure_does_not_stop_remaining_assets(self):
        """AC-4: 1 アセットの失敗が残りのアセット取得を止めない。"""
        events: list = []
        failing = _fake_asset("gguf:qwen3-asr-0.6b", ready=False, fetch_raises=RuntimeError("network down"))
        healthy = _fake_asset("chromium", ready=False)

        succeeded, failed = _run_assets([failing, healthy], events.append)

        assert succeeded == ["chromium"]
        assert failed == ["gguf:qwen3-asr-0.6b"]
        failed_events = [e for e in events if isinstance(e, AssetDownloadFailed)]
        assert len(failed_events) == 1
        assert failed_events[0].error == "network down"
        # healthy 側は failing の失敗と無関係に完了している
        assert [type(e) for e in events if e.asset == "chromium"] == [
            AssetQueued,
            AssetDownloadStarted,
            AssetDownloadCompleted,
        ]

    def test_is_ready_exception_is_folded_into_failure(self):
        """#1633-AC-2: is_ready() の例外がプロセスを殺さず、当該アセットの失敗として畳まれる。"""
        events: list = []
        broken = Asset(
            name="gguf:qwen3-asr-0.6b",
            is_ready=Mock(side_effect=ModuleNotFoundError("No module named 'playwright'")),
            fetch=Mock(),
        )
        healthy = _fake_asset("chromium", ready=False)

        succeeded, failed = _run_assets([broken, healthy], events.append)

        assert succeeded == ["chromium"]
        assert failed == ["gguf:qwen3-asr-0.6b"]
        broken.fetch.assert_not_called()
        # is_ready 例外は downloading を経ず queued → failed に落ちる
        assert [type(e) for e in events if e.asset == "gguf:qwen3-asr-0.6b"] == [
            AssetQueued,
            AssetDownloadFailed,
        ]
        failed_event = next(e for e in events if isinstance(e, AssetDownloadFailed))
        assert failed_event.error == "No module named 'playwright'"


class TestRunSetupJsonOutput:
    def test_json_mode_emits_stream_started_and_setup_completed(self, monkeypatch):
        """AC-2: --json モードで stream_started と setup_completed が JSONL として出る。"""
        out = io.StringIO()
        asset = _fake_asset("chromium", ready=True)
        monkeypatch.setattr(shepherd_setup_mod.sys, "stdout", out)
        monkeypatch.setattr(shepherd_setup_mod, "_build_assets", lambda: [asset])

        code = run_setup(json_output=True)

        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        assert code == 0
        assert lines[0]["event"] == "stream_started"
        assert lines[0]["payload"]["protocol_version"] == PROTOCOL_VERSION
        assert lines[-1]["event"] == "setup_completed"
        assert lines[-1]["payload"] == {"succeeded": ["chromium"], "failed": []}
        # 全行が valid JSON（json.loads が例外を投げないことは既に保証済み）で
        # 期待されない余計な行が混ざっていない
        assert [line_["event"] for line_ in lines] == ["stream_started", "asset_queued", "setup_completed"]

    def test_json_mode_emits_japanese_stdout_and_stderr_as_utf8_bytes(self, monkeypatch):
        """``--json`` wireはWindows localeに依存せず、両stdioをUTF-8で出す。"""
        stdout_bytes = io.BytesIO()
        stderr_bytes = io.BytesIO()
        stdout = io.TextIOWrapper(stdout_bytes, encoding="cp932", write_through=True)
        stderr = io.TextIOWrapper(stderr_bytes, encoding="cp932", write_through=True)
        asset = _fake_asset("日本語asset", ready=True)

        with monkeypatch.context() as scoped:
            scoped.setattr(shepherd_setup_mod.sys, "stdout", stdout)
            scoped.setattr(shepherd_setup_mod.sys, "stderr", stderr)
            scoped.setattr(shepherd_setup_mod, "_build_assets", lambda: [asset])
            assert run_setup(json_output=True) == 0
            stdout.flush()
            stderr.flush()

        records = [json.loads(line) for line in stdout_bytes.getvalue().decode("utf-8").splitlines()]
        assert records[-1]["payload"]["succeeded"] == ["日本語asset"]
        assert "セットアップ完了" in stderr_bytes.getvalue().decode("utf-8")
        assert stdout.encoding == "utf-8"
        assert stderr.encoding == "utf-8"

    def test_text_mode_preserves_existing_stdio_encoding(self, monkeypatch):
        """非``--json``は端末向けstdio encodingを変更しない。"""
        stdout_bytes = io.BytesIO()
        stderr_bytes = io.BytesIO()
        stdout = io.TextIOWrapper(stdout_bytes, encoding="cp932", write_through=True)
        stderr = io.TextIOWrapper(stderr_bytes, encoding="cp932", write_through=True)
        asset = _fake_asset("日本語asset", ready=True)

        with monkeypatch.context() as scoped:
            scoped.setattr(shepherd_setup_mod.sys, "stdout", stdout)
            scoped.setattr(shepherd_setup_mod.sys, "stderr", stderr)
            scoped.setattr(shepherd_setup_mod, "_build_assets", lambda: [asset])
            assert run_setup(json_output=False) == 0
            stdout.flush()

        assert stdout.encoding == "cp932"
        assert stderr.encoding == "cp932"
        assert "セットアップ完了" in stdout_bytes.getvalue().decode("cp932")

    def test_returns_nonzero_when_any_asset_fails(self, monkeypatch):
        asset = _fake_asset("chromium", ready=False, fetch_raises=RuntimeError("boom"))
        monkeypatch.setattr(shepherd_setup_mod, "_build_assets", lambda: [asset])

        code = run_setup(json_output=False)

        assert code == 1

    def test_setup_completed_is_emitted_even_when_is_ready_crashes(self, monkeypatch):
        """#1633-AC-2: is_ready() の例外でも setup_completed が出て進捗が終端に達する。"""
        out = io.StringIO()
        broken = Asset(
            name="gguf:qwen3-asr-0.6b",
            is_ready=Mock(side_effect=ModuleNotFoundError("No module named 'playwright'")),
            fetch=Mock(),
        )
        monkeypatch.setattr(shepherd_setup_mod.sys, "stdout", out)
        monkeypatch.setattr(shepherd_setup_mod, "_build_assets", lambda: [broken])

        code = run_setup(json_output=True)

        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        assert code == 1
        assert [line_["event"] for line_ in lines] == [
            "stream_started",
            "asset_queued",
            "asset_download_failed",
            "setup_completed",
        ]
        assert lines[-1]["payload"] == {"succeeded": [], "failed": ["gguf:qwen3-asr-0.6b"]}


class TestEnvelopeShape:
    def test_to_envelope_matches_wire_contract(self):
        envelope = to_envelope(AssetDownloadFailed(asset="chromium", error="boom"))

        assert set(envelope.keys()) == {"ts", "level", "stage", "event", "payload"}
        assert envelope["event"] == "asset_download_failed"
        assert envelope["level"] == "error"
        assert envelope["stage"] is None
        assert envelope["payload"] == {"asset": "chromium", "error": "boom"}
        json.loads(json.dumps(envelope, ensure_ascii=False))

    def test_stream_started_envelope_shape(self):
        envelope = stream_started_envelope()

        assert envelope["event"] == "stream_started"
        assert envelope["payload"]["protocol_version"] == PROTOCOL_VERSION
        assert "doggies_version" in envelope["payload"]

    def test_write_jsonl_line_flushes(self):
        out = io.StringIO()

        write_jsonl_line(out, {"a": 1})

        assert out.getvalue() == '{"a": 1}\n'


class TestRuntimeGatedAssets:
    """#1636: 配布 sidecar に同梱されない runtime のアセットは候補に載せない。"""

    def test_assets_absent_without_runtime(self):
        """#1636-AC-1: playwright 非導入環境では chromium を候補にすら出さない。 # [LOGIC]

        文字起こしのモデル（既定は gguf の Qwen3-ASR）は runtime 非依存（httpx は core 同梱）なので残る。
        """
        with patch.object(shepherd_setup_mod, "_runtime_available", return_value=False):
            names = [a.name for a in shepherd_setup_mod._build_assets()]
        assert names == ["gguf:qwen3-asr-0.6b"]

    def test_assets_present_with_runtime(self):
        """#1636-AC-2 / #47 AC-5: extras 導入済み環境の候補は、文字起こしのモデルと chromium だけ。 # [LOGIC]"""
        with patch.object(shepherd_setup_mod, "_runtime_available", return_value=True):
            names = [a.name for a in shepherd_setup_mod._build_assets()]
        assert names == ["gguf:qwen3-asr-0.6b", "chromium"]

    def test_runtime_available_reflects_find_spec(self):
        assert shepherd_setup_mod._runtime_available("json") is True
        assert shepherd_setup_mod._runtime_available("doggies_no_such_module") is False


class TestGgmlModelResolution:
    def test_default_resolves_qwen_only(self):
        """#3176 AC-2: 既定の設定で取るモデルは、会議後の文字起こしの Qwen3-ASR だけ。 # [LOGIC]"""
        from doggies.models.settings import Settings

        with patch.object(Settings, "load_user", return_value=Settings()):
            assert shepherd_setup_mod.resolve_model_keys() == ["qwen3-asr-0.6b"]

    @pytest.mark.parametrize(
        "model", [{"ja": "medium-q5_0"}, {"ja": "kotoba-v2"}, {"__default__": "small"}, {"en": "large-v3-turbo"}]
    )
    def test_language_map_without_live_transcription_fetches_qwen_only(self, model):
        """#3176・#3185: ``whisper.model`` に指定があっても、既定で取るのは会議後の Qwen3-ASR だけ。

        # [LOGIC]
        """
        from doggies.models.settings import Settings
        from doggies.models.whisper import WhisperConfig

        settings = Settings(whisper=WhisperConfig(model=model))
        with patch.object(Settings, "load_user", return_value=settings):
            keys = shepherd_setup_mod.resolve_model_keys()
            names = [a.name for a in shepherd_setup_mod._build_assets()]
        assert keys == ["qwen3-asr-0.6b"]
        assert "gguf:qwen3-asr-0.6b" in names and shepherd_setup_mod.is_stt_model_asset("gguf:qwen3-asr-0.6b")
        assert not [name for name in names if name.startswith("ggml:")]

    def test_json_setup_never_queues_large_model_by_default(self, tmp_path, write_ggml_model, monkeypatch):
        from doggies.models.settings import Settings
        from doggies.models.transcription import MODELS

        out = io.StringIO()
        for key in ("qwen3-asr-0.6b",):
            write_ggml_model(tmp_path / MODELS[key].file, MODELS[key].size)
        monkeypatch.setattr(shepherd_setup_mod.sys, "stdout", out)
        with (
            patch.object(Settings, "load_user", return_value=Settings()),
            patch.object(shepherd_setup_mod, "model_dir", return_value=tmp_path),
            patch.object(shepherd_setup_mod, "_runtime_available", return_value=False),
            patch.object(shepherd_setup_mod.sys, "platform", "darwin"),
            patch.object(shepherd_setup_mod, "_download_file") as download,
        ):
            assert run_setup(json_output=True) == 0
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        queued = [line["payload"]["asset"] for line in lines if line["event"] == "asset_queued"]
        assert queued == ["gguf:qwen3-asr-0.6b"]
        download.assert_not_called()


class TestGgmlAssetReadiness:
    """#1755: ggml アセットの ``is_ready`` は存在ではなくサイズ一致で判定する。"""

    def _ggml_ready(self, key: str, tmp_path: Path) -> bool:
        # 既定の取得は ggml のモデルを取らない（#3185）。1 本を名指しで取る口（``deps ensure --model``）で確かめる。
        with patch.object(shepherd_setup_mod, "model_dir", return_value=tmp_path):
            asset = shepherd_setup_mod.model_asset(key)
            assert asset.name == f"ggml:{key}"
            return asset.is_ready()

    def test_truncated_model_is_not_ready(self, tmp_path, write_ggml_model):
        """#1755-AC4: 途中で切れたファイルは False（= asset_download_started が出て取り直す）。 # [LOGIC]"""
        from doggies.models.transcription import MODELS

        model = MODELS["large-v3-turbo"]
        write_ggml_model(tmp_path / model.file, 587_456_512)  # 報告された実機の状態
        assert self._ggml_ready("large-v3-turbo", tmp_path) is False

    def test_complete_model_is_ready(self, tmp_path, write_ggml_model):
        """#1755-AC3: サイズ一致なら True（揃っている環境で再 DL しない）。 # [LOGIC]"""
        from doggies.models.transcription import MODELS

        model = MODELS["large-v3-turbo"]
        write_ggml_model(tmp_path / model.file, model.size)
        assert self._ggml_ready("large-v3-turbo", tmp_path) is True

    def test_missing_model_is_not_ready(self, tmp_path):
        """欠落は従来どおり False（回帰ガード）。 # [LOGIC]"""
        assert self._ggml_ready("large-v3-turbo", tmp_path) is False


class TestNoWhisperCppAsset:
    """文字起こしが whisper.cpp を使わなくなったので、Windows でも実行ファイルを取らない。"""

    def test_asset_absent_on_windows(self):
        """Windows でも whisper.cpp の実行ファイルを候補に出さない。 # [LOGIC]"""
        with patch.object(shepherd_setup_mod.sys, "platform", "win32"):
            names = [a.name for a in shepherd_setup_mod._build_assets()]
        assert not [name for name in names if name.startswith("whisper.cpp")]


class TestModelAssetDigest:
    """#3172: SHA-256 を宣言したモデル（Qwen3-ASR）だけ、取得のときに照合する。"""

    @pytest.mark.parametrize("key", ["qwen3-asr-0.6b", "kotoba-v2"])
    def test_fetch_passes_the_declared_digest(self, tmp_path, key):
        """[LOGIC]"""
        from doggies.models.transcription import MODELS

        with (
            patch.object(shepherd_setup_mod, "model_dir", return_value=tmp_path),
            patch.object(shepherd_setup_mod, "_download_file") as download,
        ):
            shepherd_setup_mod.model_asset(key).fetch()
        model = MODELS[key]
        download.assert_called_once_with(model.url, tmp_path / model.file, sha256=model.sha256)
        assert (model.sha256 is not None) is ("qwen3-asr-0.6b" == key)


class TestInstallFromPack:
    """依存パック（利用者が選んだフォルダ）から、ダウンロードせずにモデルを入れる。"""

    CONTENT = b"fake-qwen3-asr-model"

    @pytest.fixture
    def fake_model(self, tmp_path, monkeypatch):
        """Qwen3-ASR の宣言を、小さな中身・正しい SHA256 のものへ差し替える。置き場は tmp。"""
        import dataclasses as _dc
        import hashlib

        from doggies.models.transcription import MODELS

        key = "qwen3-asr-0.6b"
        model = _dc.replace(MODELS[key], size=len(self.CONTENT), sha256=hashlib.sha256(self.CONTENT).hexdigest())
        monkeypatch.setitem(MODELS, key, model)
        dest_dir = tmp_path / "models-dir"
        monkeypatch.setattr(shepherd_setup_mod, "model_dir", lambda: dest_dir)
        monkeypatch.setattr(shepherd_setup_mod, "_download_file", Mock(side_effect=AssertionError("通信した")))
        return model, dest_dir

    def _pack(self, tmp_path, content: bytes | None) -> Path:
        pack = tmp_path / "pack"
        (pack / "models").mkdir(parents=True)
        if content is not None:
            (pack / "models" / "Qwen3-ASR-0.6B-Q5_K_M.gguf").write_bytes(content)
        return pack

    def _events(self, capsys) -> list[dict]:
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    def _runlog_events(self) -> list[dict]:
        runs = sorted((Path.home() / ".doggies" / "logs" / "deps").glob("*-pack*"))
        assert runs, "RunLog が無い"
        return [json.loads(line) for line in (runs[-1] / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_copies_without_network(self, tmp_path, fake_model, capsys):
        """#55 AC-1: 正しいモデルを置いたフォルダから、通信せずに置き場へ写る。 # [LOGIC][MUTATING]"""
        model, dest_dir = fake_model
        code = run_pack(json_output=True, pack=self._pack(tmp_path, self.CONTENT))
        assert code == 0
        assert (dest_dir / model.file).read_bytes() == self.CONTENT
        assert shepherd_setup_mod.model_asset("qwen3-asr-0.6b", tmp_path / "pack").is_ready()
        names = [e["event"] for e in self._events(capsys)]
        assert names[0] == "stream_started" and names[-1] == "setup_completed"
        assert "asset_download_completed" in names

    def test_missing_file_fails_without_download(self, tmp_path, fake_model, capsys):
        """#55 AC-2: ファイルが無ければ理由つきで失敗し、ダウンロードしない。 # [LOGIC]"""
        code = run_pack(json_output=True, pack=self._pack(tmp_path, None))
        assert code == 1
        failed = [e for e in self._events(capsys) if e["event"] == "asset_download_failed"]
        assert failed and "ありません" in failed[0]["payload"]["error"]

    def test_digest_mismatch_leaves_nothing(self, tmp_path, fake_model, capsys):
        """#55 AC-3: SHA256 が合わなければ失敗し、置き場に .part も最終のファイルも残らない。 # [LOGIC]"""
        model, dest_dir = fake_model
        broken = bytes([self.CONTENT[0] ^ 1]) + self.CONTENT[1:]
        code = run_pack(json_output=True, pack=self._pack(tmp_path, broken))
        assert code == 1
        assert not (dest_dir / model.file).exists()
        assert not (dest_dir / (model.file + ".part")).exists()
        failed = [e for e in self._events(capsys) if e["event"] == "asset_download_failed"]
        assert "SHA256" in failed[0]["payload"]["error"]

    def test_already_ready_does_not_copy(self, tmp_path, fake_model, capsys):
        """#55 AC-4: 準備済みなら写さずに成功で終わる（フォルダが空でも）。 # [LOGIC]"""
        model, dest_dir = fake_model
        dest_dir.mkdir(parents=True)
        (dest_dir / model.file).write_bytes(self.CONTENT)
        code = run_pack(json_output=True, pack=self._pack(tmp_path, None))
        assert code == 0
        assert "asset_download_started" not in [e["event"] for e in self._events(capsys)]

    def test_runlog_records_pack_and_outcome(self, tmp_path, fake_model, capsys):
        """#55 AC-9: どのフォルダの、どのファイルを、照合の結果どうなったかを RunLog に残す。 # [LOGIC]"""
        pack = self._pack(tmp_path, b"x")
        run_pack(json_output=True, pack=pack)
        events = self._runlog_events()
        started = next(e for e in events if e["event"] == "setup_pack_started")
        assert started["payload"]["pack"] == str(pack.resolve()) or started["payload"]["pack"] == str(pack)
        assert started["payload"]["files"][0]["exists"] is True
        failed = next(e for e in events if e["event"] == "setup_pack_asset_download_failed")
        assert "サイズ" in failed["payload"]["error"]


class TestMoveFromLegacyModelDir:
    """#68: 旧の置き場（whisper-cpp）のモデルを、照合してから ``~/.doggies/models`` へ移す。"""

    CONTENT = b"fake-qwen3-asr-model-legacy"

    @pytest.fixture
    def env(self, tmp_path, monkeypatch):
        import dataclasses as _dc
        import hashlib

        from doggies.models.transcription import MODELS

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        key = "qwen3-asr-0.6b"
        model = _dc.replace(MODELS[key], size=len(self.CONTENT), sha256=hashlib.sha256(self.CONTENT).hexdigest())
        monkeypatch.setitem(MODELS, key, model)
        monkeypatch.setattr(shepherd_setup_mod, "_runtime_available", lambda _m: False)
        download = Mock(side_effect=AssertionError("通信した"))
        monkeypatch.setattr(shepherd_setup_mod, "_download_file", download)
        legacy = tmp_path / ".local" / "share" / "whisper-cpp" / "models"
        return model, legacy, tmp_path / ".doggies" / "models", download

    def _runlog_events(self, kind: str) -> list[dict]:
        runs = sorted((Path.home() / ".doggies" / "logs" / "shepherd").glob(f"*-{kind}*"))
        assert runs, "RunLog が無い"
        return [json.loads(line) for line in (runs[-1] / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_model_dir_is_under_doggies_home(self, env):
        """#68: 置き場は ``~/.doggies/models``。 # [LOGIC]"""
        from doggies.models.transcription import legacy_model_dir, model_dir

        assert model_dir() == Path.home() / ".doggies" / "models"
        assert legacy_model_dir() == Path.home() / ".local" / "share" / "whisper-cpp" / "models"

    def test_moves_without_network_and_removes_empty_dirs(self, env):
        """#68 AC-1 / AC-2 / AC-5: 通信せずに移り、空の旧フォルダは消え、経過が RunLog に残る。 # [LOGIC][MUTATING]"""
        model, legacy, dest_dir, download = env
        legacy.mkdir(parents=True)
        (legacy / model.file).write_bytes(self.CONTENT)

        assert run_setup(json_output=True) == 0

        assert (dest_dir / model.file).read_bytes() == self.CONTENT
        assert not legacy.exists() and not legacy.parent.exists()
        download.assert_not_called()
        events = self._runlog_events("setup-model-move")
        moved = next(e for e in events if e["event"] == "model_moved")
        assert moved["payload"]["src"] == str(legacy / model.file)
        assert moved["payload"]["dest"] == str(dest_dir / model.file)
        removed = [e["payload"]["path"] for e in events if e["event"] == "model_move_removed_empty_dir"]
        assert removed == [str(legacy), str(legacy.parent)]

    def test_keeps_legacy_dir_with_other_files(self, env):
        """#68 AC-2: 旧フォルダにほかのファイルがあれば残す。 # [LOGIC][MUTATING]"""
        model, legacy, dest_dir, _ = env
        legacy.mkdir(parents=True)
        (legacy / model.file).write_bytes(self.CONTENT)
        (legacy / "ggml-other.bin").write_bytes(b"x")

        assert run_setup(json_output=True) == 0

        assert (dest_dir / model.file).is_file()
        assert (legacy / "ggml-other.bin").is_file()

    def test_digest_mismatch_is_not_moved(self, env):
        """#68 AC-3: SHA256 が合わなければ移さず、旧のファイルを残して取得へ進む。 # [LOGIC][MUTATING]"""
        model, legacy, dest_dir, download = env
        legacy.mkdir(parents=True)
        broken = b"X" * len(self.CONTENT)
        (legacy / model.file).write_bytes(broken)
        download.side_effect = None

        run_setup(json_output=True)

        assert (legacy / model.file).read_bytes() == broken
        download.assert_called_once_with(model.url, dest_dir / model.file, sha256=model.sha256)
        events = self._runlog_events("setup-model-move")
        skipped = next(e for e in events if e["event"] == "model_move_skipped")
        assert skipped["payload"]["reason"] == "sha256_mismatch"
        # 移さなかったあとの取り直しの結果も、同じ RunLog に残る
        names = [e["event"] for e in events]
        assert names.index("model_move_skipped") < names.index("asset_download_completed")
        assert "setup_completed" in names

    def test_pack_installs_into_doggies_models(self, env):
        """#68 AC-4: 旧の置き場が無いとき、依存パックからは ``~/.doggies/models`` に写る。 # [LOGIC][MUTATING]"""
        model, legacy, dest_dir, _ = env
        pack = Path.home() / "pack"
        (pack / "models").mkdir(parents=True)
        (pack / "models" / model.file).write_bytes(self.CONTENT)

        assert run_pack(json_output=True, pack=pack) == 0

        assert (dest_dir / model.file).read_bytes() == self.CONTENT
        assert not legacy.exists()

    def test_no_runlog_without_legacy_models(self, env):
        """旧の置き場が無いふつうの起動では、移すための RunLog を作らない。 # [LOGIC]"""
        model, _, dest_dir, _ = env
        dest_dir.mkdir(parents=True)
        (dest_dir / model.file).write_bytes(self.CONTENT)

        assert run_setup(json_output=True) == 0

        assert not list((Path.home() / ".doggies" / "logs").glob("**/*-setup-model-move*"))
