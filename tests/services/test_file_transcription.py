"""保存済み音声のファイル転写 seam（#1557）のテスト。

優先順位「OS ネイティブ STT > Qwen3-ASR」と、転写手段が無い環境の判定（``unavailable_reason``）が
本体。実バイナリや native は呼ばず、``speech_analyzer`` と transcribe.cpp の差し込みを monkeypatch する。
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

QWEN = "transcribe-cpp:qwen3-asr-0.6b"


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


def _with_qwen(monkeypatch, result: str | None = None, *, ready: bool = True) -> list[tuple[Path, str]]:
    """transcribe.cpp の差し込みを差し替える（native を読み込まない）。"""
    calls: list[tuple[Path, str]] = []

    async def _run(path, language, rec, held):
        calls.append((path, language))
        return ft.FileRun(result, "transcribe-cpp")

    unready = None if ready else ft.Unready("モデルが未ダウンロードです\n→ doggies deps ensure --stt-models", True)
    runtime = dataclasses.replace(ft._RUNTIMES["transcribe-cpp"], run=_run, unready=lambda language, rec: unready)
    monkeypatch.setitem(ft._RUNTIMES, "transcribe-cpp", runtime)
    return calls


async def _transcribe(path: Path) -> str | None:
    """表の順に転写した本文。"""
    candidates = resolve(Purpose.POST_MEETING, "ja").candidates
    return (await ft.run_file(path, recognizers=candidates)).text


class TestUnavailableReason:
    def test_none_when_speech_analyzer_available(self, monkeypatch):
        """doggies-speech があれば Qwen3-ASR の有無は問わない。"""
        _with_speech(monkeypatch, "unused")
        _with_qwen(monkeypatch, ready=False)
        assert ft.unavailable_reason() is None

    def test_none_when_only_qwen_available(self, monkeypatch):
        _no_speech(monkeypatch)
        _with_qwen(monkeypatch)
        assert ft.unavailable_reason() is None

    def test_returns_the_fetch_hint_when_neither_available(self, monkeypatch):
        """[LOGIC] どちらも無ければ、取得を案内できる理由（Qwen3-ASR のモデル）だけを返す。"""
        _no_speech(monkeypatch)
        _with_qwen(monkeypatch, ready=False)
        assert ft.unavailable_reason() == "モデルが未ダウンロードです\n→ doggies deps ensure --stt-models"

    def test_only_unfetchable_reasons_are_not_folded_into_an_empty_message(self, monkeypatch):
        """#3176: transcribe.cpp が入らない PC（取得を案内できる理由が無い）でも、理由を空にしない。 # [LOGIC]

        whisper-cli の行があった間は、その行の理由が必ず案内できたので、空になる場合が無かった。
        """
        _no_speech(monkeypatch)
        monkeypatch.setattr(ft.transcribe_cpp, "installed", lambda: False)
        reason = ft.unavailable_reason()
        assert reason is not None and reason.strip()
        assert "doggies-speech" in reason and "transcribe-cpp" in reason


class TestTranscribeFile:
    async def test_prefers_speech_analyzer(self, monkeypatch, audio):
        """[LOGIC] AC-3: doggies-speech が使えるならそちらで転写し、Qwen3-ASR は呼ばない。"""
        speech_calls = _with_speech(monkeypatch, "ネイティブ STT の本文")
        qwen_calls = _with_qwen(monkeypatch, "Qwen3-ASR の本文")

        assert await _transcribe(audio) == "ネイティブ STT の本文"
        assert speech_calls == [(audio, "ja-JP")]  # ISO 639-1 → BCP-47 に正規化して渡す
        assert qwen_calls == []

    async def test_falls_back_to_qwen_when_speech_unavailable(self, monkeypatch, audio):
        """[LOGIC] doggies-speech 不在なら Qwen3-ASR で転写する（Windows は常にこちら）。"""
        _no_speech(monkeypatch)
        qwen_calls = _with_qwen(monkeypatch, "Qwen3-ASR の本文")

        assert await _transcribe(audio) == "Qwen3-ASR の本文"
        assert qwen_calls == [(audio, "ja")]

    async def test_falls_back_to_qwen_when_speech_returns_empty(self, monkeypatch, audio):
        """doggies-speech が空を返した場合も Qwen3-ASR へ落とす。"""
        _with_speech(monkeypatch, None)
        qwen_calls = _with_qwen(monkeypatch, "Qwen3-ASR の本文")

        assert await _transcribe(audio) == "Qwen3-ASR の本文"
        assert qwen_calls == [(audio, "ja")]

    async def test_returns_none_when_every_recognizer_fails(self, monkeypatch, audio):
        _no_speech(monkeypatch)
        _with_qwen(monkeypatch, None)

        assert await _transcribe(audio) is None

    async def test_returns_none_when_file_missing(self, monkeypatch, tmp_path):
        speech_calls = _with_speech(monkeypatch, "本文")

        assert await _transcribe(tmp_path / "absent.wav") is None
        assert speech_calls == []


class TestRecognizerTable:
    """表（``models/transcription.py``）の手段を、ここの差し込みとそろっているかの確認で読む（#3169）。"""

    def test_every_runtime_in_the_table_has_a_runtime_here(self):
        from doggies.models.transcription import RECOGNIZERS

        assert {rec.runtime for rec in RECOGNIZERS} == set(ft._RUNTIMES)

    def test_whisper_cli_is_not_a_post_meeting_runtime(self):
        """#3176 AC-1: 会議後の文字起こしに whisper-cli の差し込みが無い。 # [LOGIC]"""
        assert set(ft._RUNTIMES) == {"doggies-speech", "transcribe-cpp"}

    @pytest.mark.parametrize("speech", [True, False])
    @pytest.mark.parametrize("language", ["ja", "en"])
    async def test_run_order_follows_the_plan(self, monkeypatch, audio, speech, language):
        """doggies-speech を先に試し、空なら Qwen3-ASR を呼ぶ（#3172）。``whisper.model`` は順を変えない。 # [LOGIC]"""
        from doggies.models.settings import Settings
        from doggies.models.whisper import WhisperConfig

        whisper = WhisperConfig(model={"ja": "medium-q5_0"})
        monkeypatch.setattr(Settings, "load_user", staticmethod(lambda: Settings(whisper=whisper)))
        speech_calls = _with_speech(monkeypatch, None, available=speech)
        qwen_calls = _with_qwen(monkeypatch, "本文")
        run = await ft.run_file(audio, language=language, recognizers=ft.plan(language).candidates)
        assert run.text == "本文"
        assert speech_calls == [(audio, "ja-JP" if language == "ja" else "en-US")]
        assert qwen_calls == [(audio, language)]

    def test_missing_model_names_the_file_and_how_to_fetch_it(self, monkeypatch, tmp_path, write_ggml_model):
        """AC-3: モデルが未取得なら、どのファイルが無いかと取得方法が返り、そろった行が選ばれる（#3172）。 # [LOGIC]"""
        from doggies.models import transcription as transcription_models

        _with_speech(monkeypatch, None, available=False)
        monkeypatch.setattr(ft.transcribe_cpp, "installed", lambda: True)
        monkeypatch.setattr(transcription_models, "model_dir", lambda: tmp_path / "models")
        plan = ft.plan("ja")
        assert plan.chosen is None
        [(speech, speech_reason), (qwen, qwen_reason)] = plan.unready
        assert (speech.id, speech_reason.fetchable) == ("doggies-speech", False)
        assert qwen.id == QWEN and qwen_reason.fetchable
        assert "Qwen3-ASR-0.6B-Q5_K_M.gguf" in qwen_reason.reason
        assert "doggies deps ensure --stt-models" in qwen_reason.reason
        # 取り込み前の判定は、取得を案内できる理由だけを返す（doggies-speech の行は混ぜない）。
        assert ft.unavailable_reason() == qwen_reason.reason
        assert ft.in_use()[0] == {"language": "ja", "recognizer": None, "model_name": None}

        model = transcription_models.MODELS["qwen3-asr-0.6b"]
        write_ggml_model(tmp_path / "models" / model.file, model.size)
        assert ft.plan("ja").chosen == qwen
        assert ft.unavailable_reason() is None
        assert [entry["recognizer"] for entry in ft.in_use()] == [qwen.id, qwen.id]  # ja と en

    def test_unexpected_error_while_checking_is_kept_as_the_reason(self, monkeypatch):
        """確かめる途中で OSError が出ても plan() は返り、その行を型と文面つきで「そろっていない」に入れる。"""
        _with_speech(monkeypatch, None, available=True)
        monkeypatch.setattr(ft.transcribe_cpp, "installed", lambda: True)

        def _broken(*_, **__):
            raise OSError("stat に失敗しました")

        monkeypatch.setattr(ft, "require_model", _broken)
        plan = ft.plan("ja")
        assert plan.chosen is not None and plan.chosen.id == "doggies-speech"
        assert [(rec.id, u.reason, u.fetchable) for rec, u in plan.unready] == [
            (QWEN, "OSError: stat に失敗しました", True)
        ]


class TestTranscribeCppRuntime:
    """transcribe.cpp の差し込み（#3170）。表の Qwen3-ASR の行がこれで動く（#3172）。"""

    @pytest.mark.parametrize("speech", [True, False])
    @pytest.mark.parametrize("language", ["ja", "en"])
    def test_default_plan_puts_qwen_right_after_the_builtin_recognizer(self, monkeypatch, speech, language):
        """#3172 AC-1・AC-2: 内蔵の認識の次が transcribe.cpp の Qwen3-ASR の行。 # [LOGIC]"""
        _with_speech(monkeypatch, None, available=speech)
        candidates = ft.plan(language).candidates
        assert [rec.id for rec in candidates] == ["doggies-speech", QWEN]
        assert ft._RUNTIMES[candidates[1].runtime].in_process

    def test_unready_names_what_is_missing(self, monkeypatch, tmp_path, write_ggml_model):
        """配布物が無い → 案内できない理由。モデルが無い → 取得方法つきの理由。 # [LOGIC]"""
        from doggies.models import transcription as transcription_models
        from doggies.models.transcription import FIXED_20, Recognizer

        rec = Recognizer("transcribe-cpp", "kotoba-v2", frozenset({"ja"}), frozenset({Purpose.POST_MEETING}), FIXED_20)
        monkeypatch.setattr(ft.transcribe_cpp, "installed", lambda: False)
        missing = ft._RUNTIMES["transcribe-cpp"].unready("ja", rec)
        assert missing is not None and not missing.fetchable and "transcribe-cpp" in missing.reason

        monkeypatch.setattr(ft.transcribe_cpp, "installed", lambda: True)
        monkeypatch.setattr(transcription_models, "model_dir", lambda: tmp_path / "models")
        no_model = ft._RUNTIMES["transcribe-cpp"].unready("ja", rec)
        assert no_model is not None and no_model.fetchable and "ggml-kotoba-whisper-v2.0-q5_0.bin" in no_model.reason

        model = transcription_models.MODELS["kotoba-v2"]
        write_ggml_model(tmp_path / "models" / model.file, model.size)
        assert ft._RUNTIMES["transcribe-cpp"].unready("ja", rec) is None
        assert ft._RUNTIMES["transcribe-cpp"].in_process
        assert ft.required_paths(rec) == [None, tmp_path / "models" / model.file]


_SERVICES = Path(ft.__file__).resolve().parent
_WHISPER_MODULES = {"doggies.models.whisper", "doggies.services.whisper"}
#: transcribe.cpp の差し込み（``file_transcription.py`` のうちの、この 3 つの関数）。
_TRANSCRIBE_CPP_PLUG = ("_load_transcribe_cpp", "_run_transcribe_cpp", "_transcribe_cpp_unready")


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
    """#3191 AC-3: transcribe.cpp の差し込みは、whisper.cpp 用のモジュールを読まない。

    直接の import と参照で確かめる（``Settings`` を読むだけで ``models.whisper`` は推移的に読み込まれるので、
    ``sys.modules`` では確かめられない）。
    """

    @pytest.mark.parametrize(
        "module", ["services/transcribe_cpp.py", "services/transcription_rules.py", "models/transcription.py"]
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
        """transcribe.cpp の本文（``file_body``）は、whisper.cpp の診断の行に見える行も落とさない。 # [LOGIC]"""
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


class TestGgufRowFromTheTable:
    """#3191 AC-4: GGUF のモデルの宣言と行を差し込むと、口が候補に入れ、そろっているかの確認と取得方法の案内が働く。"""

    @pytest.fixture
    def gguf(self, monkeypatch, tmp_path, gguf_row):
        from doggies.models import transcription as tr
        from doggies.models.settings import Settings

        row, model = gguf_row, tr.MODELS[gguf_row.model]
        monkeypatch.setattr(tr, "model_dir", lambda: tmp_path / "models")
        monkeypatch.setattr(ft.transcribe_cpp, "installed", lambda: True)
        monkeypatch.setattr(Settings, "load_user", staticmethod(Settings))
        _with_speech(monkeypatch, None, available=False)
        return row, model, tmp_path / "models" / model.file

    @pytest.mark.parametrize("language", ["ja", "en"])
    def test_missing_model_names_the_file_and_how_to_fetch_it(self, gguf, language):
        """[LOGIC]"""
        row, _, path = gguf
        plan = ft.plan(language)
        assert plan.candidates[0] == row
        reasons = dict(plan.unready)
        assert row in reasons and reasons[row].fetchable
        assert str(path) in reasons[row].reason
        assert "未ダウンロード" in reasons[row].reason
        assert reasons[row].reason.endswith("→ doggies deps ensure --stt-models を実行してダウンロードしてください。")
        assert plan.chosen is None  # 差し込んだ行も Qwen3-ASR も未取得

    def test_broken_model_is_named_as_broken(self, gguf, write_ggml_model):
        """[LOGIC]"""
        row, model, path = gguf
        write_ggml_model(path, model.size - 1)
        reason = dict(ft.plan("ja").unready)[row].reason
        assert "壊れています" in reason and "doggies deps ensure --stt-models" in reason

    @pytest.mark.parametrize("language", ["ja", "en"])
    def test_ready_model_is_chosen(self, gguf, write_ggml_model, language):
        """[LOGIC]"""
        row, model, path = gguf
        write_ggml_model(path, model.size)
        plan = ft.plan(language)
        assert plan.chosen == row
        assert ft.required_paths(row) == [None, path]

    def test_fetch_targets_include_the_first_model_of_the_plan(self, gguf):
        """取得方法の案内（deps ensure --stt-models）が、その行のモデルを取得対象に入れる。 # [LOGIC]"""
        from doggies.commands.shepherd import setup

        row, model, path = gguf
        assert row.model in setup._resolve_model_keys()
        asset = setup.model_asset(row.model or "")
        # 名前は宣言の形式から（#3172）。gguf: でも --stt-models の対象になる。
        assert asset.name == f"gguf:{row.model}" and not asset.is_ready()
        assert setup.is_stt_model_asset(asset.name)


class TestSpecialTokens:
    """#3172: transcribe.cpp の本文から特殊トークンを取り除く決まり。"""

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
