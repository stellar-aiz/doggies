"""保存済み音声のファイル転写 seam（#1557）のテスト。

優先順位「OS ネイティブ STT > Haas-ja」と、転写手段が無い環境の判定（``unavailable_reason``）が
本体。実バイナリや native は呼ばず、``speech_analyzer`` と ONNX Runtime の差し込みを monkeypatch する。
"""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

from doggies.models.transcription import Purpose, resolve
from doggies.services import file_transcription as ft
from tests.models.test_transcription import imported_names

QWEN = "onnxruntime:haas-ja-v1.5-int8"


@pytest.fixture
def audio(tmp_path: Path) -> Path:
    path = tmp_path / "audio.wav"
    path.write_bytes(b"\x00fake-audio")
    return path


def _with_speech(monkeypatch, result: str | None, *, available: bool = True) -> list[tuple[Path, str]]:
    """doggies-speech 側を差し替える。

    ``transcribe_audio`` は必ず差し替える（素通しすると実バイナリを spawn してしまい、
    検証結果が開発機の ``make speech`` 済みかどうかに左右される）。``available`` は
    ``unavailable_reason`` が見る ``is_available`` の側。
    """
    calls: list[tuple[Path, str]] = []

    async def _transcribe(path, locale="ja-JP", *, timeout=None):
        calls.append((path, locale))
        return result

    monkeypatch.setattr(ft.speech_analyzer, "is_available", lambda: available)
    monkeypatch.setattr(ft.speech_analyzer, "transcribe_audio", _transcribe)
    return calls


def _no_speech(monkeypatch) -> list[tuple[Path, str]]:
    """doggies-speech が無い環境（転写は常に None）。"""
    return _with_speech(monkeypatch, None, available=False)


def _with_standard(monkeypatch, result: str | None = None, *, ready: bool = True) -> list[tuple[Path, str]]:
    """ONNX Runtime の差し込みを差し替える（native を読み込まない）。"""
    calls: list[tuple[Path, str]] = []

    async def _run(path, language, rec, held):
        calls.append((path, language))
        return ft.FileRun(result, "onnxruntime")

    unready = None if ready else ft.Unready("モデルが未ダウンロードです\n→ doggies deps ensure --stt-models", True)
    runtime = dataclasses.replace(ft._RUNTIMES["onnxruntime"], run=_run, unready=lambda language, rec: unready)
    monkeypatch.setitem(ft._RUNTIMES, "onnxruntime", runtime)
    return calls


async def _transcribe(path: Path) -> str | None:
    """表の順に転写した本文。"""
    candidates = resolve(Purpose.POST_MEETING, "ja").candidates
    return (await ft.run_file(path, recognizers=candidates)).text


class TestUnavailableReason:
    def test_requires_standard_even_when_speech_available(self, monkeypatch):
        """標準モデルが必要。"""
        _with_speech(monkeypatch, "unused")
        _with_standard(monkeypatch, ready=False)
        assert ft.unavailable_reason()

    def test_none_when_only_standard_available(self, monkeypatch):
        _no_speech(monkeypatch)
        _with_standard(monkeypatch)
        assert ft.unavailable_reason() is None

    def test_returns_the_fetch_hint_when_neither_available(self, monkeypatch):
        """[LOGIC] どちらも無ければ、取得を案内できる理由（Haas-ja のモデル）だけを返す。"""
        _no_speech(monkeypatch)
        _with_standard(monkeypatch, ready=False)
        assert ft.unavailable_reason() == "モデルが未ダウンロードです\n→ doggies deps ensure --stt-models"

    def test_only_unfetchable_reasons_are_not_folded_into_an_empty_message(self, monkeypatch):
        """#3176: ONNX Runtime が入らない PC（取得を案内できる理由が無い）でも、理由を空にしない。 # [LOGIC]

        whisper-cli の行があった間は、その行の理由が必ず案内できたので、空になる場合が無かった。
        """
        _no_speech(monkeypatch)
        monkeypatch.setattr(ft.onnx_speech, "installed", lambda: False)
        reason = ft.unavailable_reason()
        assert reason is not None and reason.strip()
        assert "doggies-speech" in reason and "ONNX Runtime" in reason


class TestTranscribeFile:
    @pytest.mark.asyncio
    async def test_standard_before_speech(self, monkeypatch, audio):
        apple = _with_speech(monkeypatch, "補助")
        calls = _with_standard(monkeypatch, "標準")
        assert await _transcribe(audio) == "標準"
        assert len(calls) == 1 and apple == []
        assert await _transcribe(audio.parent / "missing.wav") is None


class TestRecognizerTable:
    """表（``models/transcription.py``）の手段を、ここの差し込みとそろっているかの確認で読む（#3169）。"""

    def test_every_runtime_in_the_table_has_a_runtime_here(self):
        from doggies.models.transcription import RECOGNIZERS

        assert {rec.runtime for rec in RECOGNIZERS} == set(ft._RUNTIMES)

    def test_whisper_cli_is_not_a_post_meeting_runtime(self):
        """#3176 AC-1: 会議後の文字起こしに whisper-cli の差し込みが無い。 # [LOGIC]"""
        assert set(ft._RUNTIMES) == {"doggies-speech", "onnxruntime"}

    @pytest.mark.parametrize("language", ["ja", "en"])
    def test_missing_model_requires_setup(self, tmp_path, monkeypatch, language):
        from doggies.models import transcription

        monkeypatch.setattr(transcription, "model_dir", lambda: tmp_path)
        _with_speech(monkeypatch, "準備済み")
        plan = ft.plan(language)
        assert not plan.chosen and "deps ensure" in plan.unready[0][1].reason
        assert len(ft.required_paths(plan.candidates[0])) == (10 if language == "ja" else 5)


_SERVICES = Path(ft.__file__).resolve().parent
_WHISPER_MODULES = {"doggies.models.whisper", "doggies.services.whisper"}
#: ONNX Runtime の差し込み（``file_transcription.py`` のうちの、この 3 つの関数）。
_TRANSCRIBE_CPP_PLUG = ("_decode", "_run_onnx_speech", "_onnx_speech_unready")


def _runtime_import_nodes(nodes: Iterable[ast.AST]) -> Iterator[ast.Import | ast.ImportFrom]:
    for node in nodes:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
            yield from _runtime_import_nodes(node.orelse)  # 型注釈のためだけの import は数えない
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        else:
            yield from _runtime_import_nodes(ast.iter_child_nodes(node))


def _imports(path: Path) -> set[str]:
    """ファイルが実行時に直接 import するモジュール（``from a import b`` は ``a.b`` も数える）。"""
    found: set[str] = set()
    for node in _runtime_import_nodes(ast.parse(path.read_text(encoding="utf-8")).body):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


class TestTranscribeCppPlugDoesNotReadWhisper:
    """#3191 AC-3: ONNX Runtime の差し込みは、whisper.cpp 用のモジュールを読まない。

    直接の import と参照で確かめる（``Settings`` を読むだけで ``models.whisper`` は推移的に読み込まれるので、
    ``sys.modules`` では確かめられない）。
    """

    @pytest.mark.parametrize(
        "module", ["services/onnx_speech.py", "services/transcription_rules.py", "models/transcription.py"]
    )
    def test_modules_the_plug_relies_on_do_not_import_whisper(self, module):
        """[LOGIC]"""
        assert not _imports(_SERVICES.parent / module) & _WHISPER_MODULES

    def test_file_transcription_does_not_import_whisper(self):
        """#3176: 会議後の文字起こしは whisper.cpp 用のモジュールを読まない。 # [LOGIC]"""
        assert not _imports(_SERVICES / "file_transcription.py") & _WHISPER_MODULES

    def test_plug_functions_do_not_refer_to_whisper(self):
        """[LOGIC]"""
        tree = ast.parse((_SERVICES / "file_transcription.py").read_text(encoding="utf-8"))
        functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assert set(_TRANSCRIBE_CPP_PLUG) <= set(functions)
        for name in _TRANSCRIBE_CPP_PLUG:
            names = {node.id for node in ast.walk(functions[name]) if isinstance(node, ast.Name)}
            assert "whisper" not in names, name

    def test_common_rules_are_not_read_through_services_whisper(self):
        """移した共通の決まりを、本体が ``services/whisper.py`` から読まない（置き場が 2 つに見えない）。 # [LOGIC]"""
        moved = {
            "FileRun",
            "file_body",
            "file_threads",
            "FILE_TRANSCRIBE_TIMEOUT_SEC",
            "clean_line",
            "ANSI_RE",
        }
        offenders = {
            path: names & moved for path, names in imported_names("doggies.services.whisper").items() if names & moved
        }
        assert offenders == {}


class TestWhisperCppStdoutRules:
    """#3176 AC-7: whisper.cpp の標準出力に固有の規則は ``services/whisper.py`` に置き、会議後の本文には掛けない。"""

    def test_rules_module_has_no_whisper_cpp_stdout_rules(self):
        """``transcription_rules.py`` に ``whisper_``・``ggml_`` で始まる行の除外が残っていない。 # [LOGIC]"""
        source = (_SERVICES / "transcription_rules.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        assigned = {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
        assert "is_debug_line" not in defined and "DEBUG_PREFIXES" not in assigned
        assert '"whisper_"' not in source and '"ggml_"' not in source

    def test_file_body_keeps_lines_that_look_like_whisper_debug_output(self):
        """ONNX Runtime の本文（``file_body``）は、whisper.cpp の診断の行に見える行も落とさない。 # [LOGIC]"""
        from doggies.services.transcription_rules import file_body

        text = "whisper_の話\nggml_形式\ninit: 開始\nload_backend: x\n[BLANK_AUDIO]\n本文"
        assert file_body(text) == "whisper_の話\nggml_形式\ninit: 開始\nload_backend: x\n本文"

    async def test_whisper_run_file_still_drops_debug_lines(self, monkeypatch, tmp_path):
        """ライブの文字起こしが使う ``whisper.run_file`` は、これまでどおり診断の行を落とす。 # [LOGIC]"""
        import asyncio

        from doggies.services import whisper

        class _Proc:
            pid = 1
            returncode = 0

            async def communicate(self):
                debug = b"whisper_init: x\nggml_metal: y\ninit: z\nload_backend: w\n"
                return debug + b"\x1b[32m\xe6\x9c\xac\xe6\x96\x87\x1b[0m\n[BLANK_AUDIO]\n", b""

        async def _spawn(*_, **__):
            return _Proc()

        monkeypatch.setattr(whisper, "preflight_file", lambda *a, **k: (tmp_path / "w", tmp_path / "m"))
        monkeypatch.setattr(whisper, "_lower_priority", lambda pid: "below_normal")
        monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
        run = await whisper.run_file(tmp_path / "a.wav")
        assert run.text == "本文"


class TestModelFormats:
    def test_every_row_uses_a_format_its_runtime_reads(self):
        """表の不変則（#3191）: 行のモデルの形式を、その実行基盤が読める。 # [LOGIC]"""
        from doggies.models.transcription import MODELS, RECOGNIZERS

        for rec in RECOGNIZERS:
            if rec.model is not None:
                assert MODELS[rec.model].format in ft._RUNTIMES[rec.runtime].formats, rec.id


class TestSpecialTokens:
    """#3172: ONNX Runtime の本文から特殊トークンを取り除く決まり。"""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("本文です。", ("本文です。", [], 0)),
            ("本文。<|endoftext|>Unrelated.", ("本文。", ["endoftext"], len("Unrelated."))),
            ("<|ja|>本文<|notimestamps|>。", ("本文。", ["ja", "notimestamps"], 0)),
            ("a<|endoftext|>b<|endoftext|>c", ("a", ["endoftext"], len("b<|endoftext|>c"))),
            ("a < b | c > d", ("a < b | c > d", [], 0)),
            ("x <|im_end|> y", ("x y", ["im_end"], 0)),
            ("x<|im_end|> y", ("x y", ["im_end"], 0)),
            ("x <|a|> <|b|> y", ("x y", ["a", "b"], 0)),
            ("x <|a|>\n<|b|> y", ("x \n y", ["a", "b"], 0)),
            ("目印  の無い  本文\t です ", ("目印  の無い  本文\t です ", [], 0)),
        ],
    )
    def test_strip_special_tokens(self, text, expected):
        """[LOGIC]"""
        from doggies.services.transcription_rules import strip_special_tokens

        assert strip_special_tokens(text) == expected
