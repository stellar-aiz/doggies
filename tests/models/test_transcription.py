"""文字起こしの手段の表と、使う手段を決める口（#3169）。"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest

from doggies.models import transcription as tr
from doggies.models.transcription import (
    FIXED_20,
    FIXED_CHUNK_SECONDS,
    RECOGNIZERS,
    SNAP_25,
    Chunking,
    Purpose,
    Unready,
    frame_loudness,
    quiet_frame_samples,
    quietest_bounds,
    resolve,
)
from doggies.models.whisper import MODEL_KEYS


def _speech_unready(rec):
    """内蔵の認識（doggies-speech）がそろっていない PC。Windows と、macOS 26 より前の PC はこの場合に当たる。"""
    return Unready("doggies-speech が見つかりません", fetchable=False) if rec.runtime == "doggies-speech" else None


QWEN = "transcribe-cpp:qwen3-asr-0.6b"


class TestTable:
    def test_post_meeting_rows_are_os_speech_and_qwen_only(self):
        """#3176 AC-1: 会議後の表の行は OS 内蔵の認識と Qwen3-ASR だけ（whisper-cli の行が無い）。 # [LOGIC]"""
        rows = [rec.id for rec in RECOGNIZERS if Purpose.POST_MEETING in rec.purposes]
        assert rows == ["doggies-speech", QWEN]
        assert not [rec for rec in RECOGNIZERS if rec.runtime == "whisper-cli"]

    def test_qwen_row_handles_japanese_and_english_with_transcribe_cpp(self):
        """#3172: Qwen3-ASR の行は transcribe.cpp、日本語と英語。内蔵の認識の次に並ぶ。

        #3175: 切る位置をいちばん静かな所に寄せる（上限 25 秒）。 # [LOGIC]
        """
        assert [rec.id for rec in RECOGNIZERS][:2] == ["doggies-speech", QWEN]
        row = RECOGNIZERS[1]
        assert row.languages == {"ja", "en"} and row.chunking == SNAP_25 == Chunking("snap_to_silence", 25)
        assert tr.MODELS["qwen3-asr-0.6b"].format == "gguf"

    def test_qwen_model_is_pinned_to_a_commit_and_a_digest(self):
        """#3172: 既定のモデルの取得元は commit に固定し、SHA-256 で照合する（resolve/main/ を使わない）。 # [LOGIC]"""
        qwen = tr.MODELS["qwen3-asr-0.6b"]
        assert "/resolve/main/" not in qwen.url
        assert "/resolve/7e7c69a577fa2725dfedbe34b5e999336e30a19b/" in qwen.url
        assert qwen.sha256 is not None and len(qwen.sha256) == 64
        assert all(model.sha256 is None for key, model in tr.MODELS.items() if model.format == "ggml")

    def test_every_row_is_for_post_meeting_and_only_qwen_snaps_to_silence(self):
        """#3175 AC-7: Qwen3-ASR 以外の行（OS 内蔵の認識）は固定 20 秒のまま。 # [LOGIC]"""
        assert all(rec.purposes == {Purpose.POST_MEETING} for rec in RECOGNIZERS)
        assert [rec.id for rec in RECOGNIZERS if rec.chunking != FIXED_20] == [QWEN]
        assert FIXED_20 == Chunking("fixed", FIXED_CHUNK_SECONDS) and FIXED_CHUNK_SECONDS == 20

    def test_chunk_length_is_written_once_in_the_table(self):
        """AC-5: 区間の長さの数字は表の 1 か所だけ。 # [LOGIC]"""
        tree = ast.parse(Path(tr.__file__).read_text(encoding="utf-8"))
        twenties = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == FIXED_CHUNK_SECONDS]
        assert len(twenties) == 1


class TestResolveOrder:
    """#3172 AC-1・AC-2: 内蔵の認識 → Qwen3-ASR の順。設定（``whisper.model``）は会議後の手段を変えない（#3176）。"""

    @pytest.mark.parametrize("language", ["ja", "en"])
    def test_builtin_recognizer_ready(self, language):
        """内蔵の認識がそろっている macOS: doggies-speech が先頭。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, language)
        assert plan.chosen is not None and plan.chosen.id == "doggies-speech"
        assert [rec.id for rec in plan.candidates] == ["doggies-speech", QWEN]

    @pytest.mark.parametrize("language", ["ja", "en"])
    def test_no_builtin_recognizer_puts_qwen_first(self, language):
        """内蔵の認識がそろっていない PC（Windows はこの場合に当たる）: ja も en も Qwen3-ASR。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, language, _speech_unready)
        assert [rec.id for rec in plan.candidates] == ["doggies-speech", QWEN]
        assert plan.chosen is not None and plan.chosen.id == QWEN
        assert plan.model == "qwen3-asr-0.6b"
        assert [(rec.id, u.fetchable) for rec, u in plan.unready] == [("doggies-speech", False)]

    def test_resolve_does_not_read_the_whisper_setting(self):
        """#3176: 口は設定を受け取らない（``whisper.model`` はライブの文字起こしだけが読む）。 # [LOGIC]"""
        import inspect

        assert list(inspect.signature(resolve).parameters) == ["purpose", "language", "unready"]

    def test_other_languages_drop_qwen_by_language(self):
        """扱える言語に無い会議の言語では、Qwen3-ASR の行を言語を理由に外す。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, "de")
        assert [rec.id for rec in plan.candidates] == ["doggies-speech"]
        assert [(d.recognizer.id, d.reason) for d in plan.dropped] == [(QWEN, "language")]


class TestUnready:
    def test_unready_rows_stay_in_order_and_carry_the_reason(self):
        """AC-3: Qwen3-ASR のモデルが未取得なら、その行と理由（取得方法つき）が返る。 # [LOGIC]"""
        reason = "音声認識モデルが未ダウンロードです: Qwen3-ASR 0.6B Q5_K_M\n→ doggies deps ensure --stt-models"

        def unready(rec):
            return Unready(reason, fetchable=True) if rec.model == "qwen3-asr-0.6b" else None

        plan = resolve(Purpose.POST_MEETING, "ja", unready)
        assert [rec.id for rec in plan.candidates] == ["doggies-speech", QWEN]
        assert plan.chosen is not None and plan.chosen.id == "doggies-speech"
        assert [(rec.id, u.reason) for rec, u in plan.unready] == [(QWEN, reason)]

    def test_nothing_ready_returns_only_reasons(self):
        """AC-3: 1 行もそろっていなければ、選ぶ手段は無く、理由だけが返る。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, "ja", lambda rec: Unready(rec.id, rec.model is not None))
        assert plan.chosen is None
        assert [u.reason for _, u in plan.unready] == ["doggies-speech", QWEN]


class TestRepresentativeRow:
    """#3217: 録音 1 本を代表する行（モデル名・区間の切り方・途中結果の照合）は、その PC で使える先頭の行 1 つ。"""

    def test_model_comes_from_the_chosen_row_when_the_first_row_is_unready(self):
        """AC-1: 先頭の行（OS 内蔵の認識）が使えない PC → 記録するモデルは実際に処理する Qwen3-ASR。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, "ja", _speech_unready)
        assert plan.chosen is not None and plan.model == plan.chosen.model == "qwen3-asr-0.6b"
        assert plan.chunking == plan.chosen.chunking

    def test_os_speech_chosen_has_no_model(self):
        """OS 内蔵の認識が使える PC → モデルを持たないので ``None``（候補の Qwen3-ASR の名前を借りない）。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, "ja")
        assert plan.chosen is not None and plan.chosen.id == "doggies-speech"
        assert plan.model is None and plan.chunking == FIXED_20

    def test_nothing_ready_uses_the_first_candidate(self):
        """1 つもそろっていなければ、候補の先頭の行（モデル名も切り方も同じ行）。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, "ja", lambda rec: Unready("無い", fetchable=False))
        assert plan.chosen is None
        assert plan.model is plan.candidates[0].model is None
        assert plan.chunking == plan.candidates[0].chunking


_REPO = Path(__file__).resolve().parents[2]


@functools.cache
def _import_froms() -> tuple[tuple[str, str, frozenset[str]], ...]:
    """src と scripts の各ファイルの ``from <module> import <names>``（ファイル、モジュール、名前）。1 回だけ読む。"""
    found = []
    for path in [*(_REPO / "src").rglob("*.py"), *(_REPO / "scripts").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                names = frozenset(alias.name for alias in node.names)
                found.append((str(path.relative_to(_REPO)), node.module, names))
    return tuple(found)


def imported_names(module: str) -> dict[str, set[str]]:
    """src と scripts の各ファイルが ``from <module> import ...`` で読む名前（#3191 の置き場の検査が使う）。"""
    found: dict[str, set[str]] = {}
    for path, imported_from, names in _import_froms():
        if imported_from == module:
            found.setdefault(path, set()).update(names)
    return found


class TestModelDeclarations:
    """#3191: モデルのファイルの宣言は実行基盤に依らない一覧 1 つ（``models/transcription.py``）。"""

    def test_model_keys_keep_their_values_and_order(self):
        """``whisper.model`` に書ける値は、変更前の手書きの並びと同じ。 # [LOGIC]"""
        assert MODEL_KEYS == [
            "kotoba-v2",
            "kotoba-v2-full",
            "large-v3-turbo",
            "small",
            "medium",
            "medium-q5_0",
            "large-v3",
        ]

    def test_every_row_names_a_declared_model(self):
        assert all(rec.model in tr.MODELS for rec in RECOGNIZERS if rec.model is not None)

    def test_moved_names_are_read_from_one_place(self):
        """本体は、移した宣言を ``models/whisper.py`` から読まない（置き場が 2 つに見えない）。 # [LOGIC]"""
        moved = {"Model", "MODELS", "model_dir", "model_path_for_key", "ModelState", "model_state"}
        offenders = {
            path: names & moved for path, names in imported_names("doggies.models.whisper").items() if names & moved
        }
        assert offenders == {}


class TestSelectableModelsAreDecidedInOnePlace:
    """「設定で選べるモデル」（ライブの文字起こしが読む）は ``MODEL_KEYS`` の 1 か所で決まる（#3172 AC-10）。"""

    def test_model_keys_are_assigned_once(self):
        """``MODEL_KEYS`` を代入しているのは ``models/whisper.py`` の 1 か所だけ。 # [LOGIC]"""
        assigned = []
        for path in (_REPO / "src").rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
                if isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
                    isinstance(t, ast.Name) and t.id == "MODEL_KEYS" for t in targets
                ):
                    assigned.append(path.relative_to(_REPO).as_posix())
        assert assigned == ["src/doggies/models/whisper.py"]

    def test_resolve_does_not_name_a_runtime(self):
        """口は実行基盤の名前で絞らない。 # [LOGIC]"""
        tree = ast.parse(Path(tr.__file__).read_text(encoding="utf-8"))
        body = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "resolve")
        constants = {n.value for n in ast.walk(body) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        assert "whisper-cli" not in constants


class TestRowsAddedToTheTable:
    """#3191 AC-4: モデルの宣言 1 件と行 1 つを足すだけで候補に入る。"""

    @pytest.mark.parametrize("language", ["ja", "en"])
    def test_gguf_row_becomes_a_candidate(self, gguf_row, language):
        """[LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, language)
        assert [rec.id for rec in plan.candidates] == [gguf_row.id, "doggies-speech", QWEN]
        assert plan.chosen == gguf_row and plan.model == gguf_row.model

    def test_unready_gguf_row_falls_through_to_the_next(self, gguf_row):
        """[LOGIC]"""
        plan = resolve(
            Purpose.POST_MEETING, "ja", lambda rec: Unready("無い", fetchable=True) if rec == gguf_row else None
        )
        assert plan.chosen is not None and plan.chosen.id == "doggies-speech"


RATE = 16_000
FRAME = quiet_frame_samples(RATE)
LOUD, QUIET = 10**9, 10**3


def _loudness(seconds: float, *, quiet: tuple[tuple[float, float], ...] = (), level: int = LOUD) -> list[int]:
    """``seconds`` 秒ぶんの枠ごとの音の大きさ。``quiet`` の範囲（秒）だけ小さい。"""
    count = int(seconds * RATE) // FRAME
    out = [level] * count
    for start, end in quiet:
        for f in range(int(start * RATE) // FRAME, min(count, int(end * RATE) // FRAME)):
            out[f] = QUIET
    return out


def _assert_cover(bounds: list[tuple[int, int]], frames: int, cap_s: int) -> None:
    assert bounds[0][0] == 0 and bounds[-1][1] == frames
    assert all(a[1] == b[0] for a, b in zip(bounds, bounds[1:], strict=False))  # 隙間も重なりも無い
    assert all(0 < end - start <= cap_s * RATE for start, end in bounds)


def _assert_cover_rate(bounds: list[tuple[int, int]], frames: int, cap: int) -> None:
    assert bounds[0][0] == 0 and bounds[-1][1] == frames
    assert all(a[1] == b[0] for a, b in zip(bounds, bounds[1:], strict=False))
    assert all(0 < end - start <= cap for start, end in bounds)


class TestQuietestBounds:
    """#3175: 録音の全体を区間で覆い、切る位置だけいちばん静かな所に寄せる規則（音の大きさだけで決める）。"""

    def test_frame_is_32_ms(self):
        assert (quiet_frame_samples(16_000), quiet_frame_samples(48_000)) == (512, 1536)

    def test_cuts_land_in_silence_and_cover_everything(self):
        """AC-2: 発話と無音が交互 → 全体を隙間・重なり無く覆い、25 秒以内で、切る位置が無音の中。 # [LOGIC]"""
        total = 120.0
        quiet = tuple((start, start + 1.5) for start in [18.0 + 19.5 * i for i in range(6)])
        frames = int(total * RATE)
        bounds = quietest_bounds(frames, RATE, SNAP_25, _loudness(total, quiet=quiet))
        _assert_cover(bounds, frames, 25)
        for _, cut in bounds[:-1]:
            assert any(start * RATE <= cut <= end * RATE for start, end in quiet), cut / RATE

    def test_without_silence_cuts_at_the_quietest_point_between_half_and_cap(self):
        """AC-3: 25 秒より長く無音が無い → 始点から 12.5〜25 秒のいちばん静かな所で切れ、25 秒以内。 # [LOGIC]"""
        total = 100.0
        loudness = _loudness(total)
        loudness[int(40 * RATE) // FRAME] = LOUD // 2  # いちばん静かな所（無音ではない）
        frames = int(total * RATE)
        bounds = quietest_bounds(frames, RATE, SNAP_25, loudness)
        _assert_cover(bounds, frames, 25)
        for start, end in bounds[:-1]:
            assert 12.5 * RATE <= end - start <= 25 * RATE
        assert any(abs(end / RATE - 40.0) < 0.15 for _, end in bounds[:-1])

    def test_ties_cut_at_the_later_point(self):
        """同じ静かさが続くときは後ろで切る（計測の規則と同じ）。 # [LOGIC]"""
        frames = 30 * RATE
        bounds = quietest_bounds(frames, RATE, SNAP_25, _loudness(30))
        assert 24.8 * RATE < bounds[0][1] <= 25 * RATE

    def test_without_loudness_cuts_at_the_cap(self):
        """音の大きさを測れなかった → すべて上限で切る（全体を覆い、25 秒以内）。 # [LOGIC]"""
        frames = 60 * RATE + 7
        assert quietest_bounds(frames, RATE, SNAP_25, None) == [
            (0, 25 * RATE),
            (25 * RATE, 50 * RATE),
            (50 * RATE, frames),
        ]

    @pytest.mark.parametrize(("frames", "expected"), [(0, []), (1, [(0, 1)]), (25 * RATE, [(0, 25 * RATE)])])
    def test_short_recordings_are_one_interval_or_none(self, frames, expected):
        """修正提案 6: 上限以下は切らない。長さ 0 は区間なし。 # [LOGIC]"""
        assert quietest_bounds(frames, RATE, SNAP_25, None) == expected

    @pytest.mark.parametrize("count", [1, 3, 5, 6, 7, 8])
    def test_fewer_frames_than_the_smoothing_width_stay_in_range(self, count):
        """均しの幅（7 枠）より枠が少なくても、入力と同じ長さで均し、測った枠の外で切らない。 # [LOGIC]

        製品の経路（上限を超える録音）では起きないが、関数を直接呼んだときの防御。8 Hz（1 枠 = 1 標本）・上限 1 秒
        （8 標本）で、測った枠が ``count`` 個しか無い録音を切る。
        """
        rate, one_second = 8, Chunking("snap_to_silence", 1)
        frames = 16
        bounds = quietest_bounds(frames, rate, one_second, [5] * count)
        _assert_cover_rate(bounds, frames, rate)
        first_cut = bounds[0][1]
        assert first_cut == rate or first_cut < count, (count, bounds)  # 測った枠の中か、測れていなければ上限

    def test_zero_cap_is_refused_instead_of_looping(self):
        """サンプルレートが 0 の壊れた WAV でも、切る位置が進まないまま回り続けない。 # [LOGIC]"""
        with pytest.raises(ValueError, match="上限が 0 以下"):
            quietest_bounds(100, 0, SNAP_25, None)

    def test_loudness_is_an_exact_integer_sum_of_squares(self):
        """音の大きさは整数の二乗和（浮動小数を使わない）。全チャンネルを足し、端の欠けた枠は数えない。 # [LOGIC]"""
        from array import array

        pcm = array("h", [32767, -32768, 3, -4, 5, 6, 7]).tobytes()
        mono = frame_loudness(pcm, 1, 2)
        assert str(mono.dtype) == "int64" and mono.tolist() == [32767**2 + 32768**2, 9 + 16, 25 + 36]
        stereo = frame_loudness(pcm, 2, 1)
        assert stereo.tolist() == [32767**2 + 32768**2, 9 + 16, 25 + 36]


class TestPlanChunking:
    """#3175: 録音 1 本の切り方は、そろっている先頭の行の宣言で決まる。"""

    def test_os_recognizer_keeps_the_fixed_chunk(self):
        """AC-7: OS 内蔵の認識がそろっている → 固定 20 秒。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, "ja")
        assert plan.chosen is not None and plan.chosen.id == "doggies-speech"
        assert plan.chunking == FIXED_20

    def test_qwen_chosen_snaps_to_silence(self):
        """Windows（OS 内蔵の認識がそろっていない）→ Qwen3-ASR の切り方。 # [LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, "ja", _speech_unready)
        assert plan.chosen is not None and plan.chosen.id == QWEN
        assert plan.chunking == SNAP_25
