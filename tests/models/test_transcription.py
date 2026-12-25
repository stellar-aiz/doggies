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


class TestTable:
    @pytest.mark.parametrize(("language", "key"), [("ja", "haas-ja-v1.5-int8"), ("en", "parakeet-tdt-0.6b-v2-int8")])
    def test_language_standard_before_rescue(self, language, key):
        for check in (lambda _: None, _speech_unready):
            plan = resolve(Purpose.POST_MEETING, language, check)
            assert [r.id for r in plan.candidates] == ["onnxruntime:" + key, "doggies-speech"]
            assert plan.model == key and plan.chosen == plan.candidates[0]
            assert plan.chunking == SNAP_25 == Chunking("snap_to_silence", 25)
            assert plan.candidates[1].chunking == FIXED_20
            assert len(plan.dropped) == 1
        plan = resolve(Purpose.POST_MEETING, language, lambda r: Unready("不足", True) if r.model else None)
        assert plan.chosen is None and plan.model == key
        assert plan.unready[0][1].fetchable

    def test_all_assets_pinned(self):
        import re

        assert list(map(len, tr.STANDARD_FILES.values())) == [9, 4]
        for key, files in tr.STANDARD_FILES.items():
            assert key in files
            for name in files:
                m = tr.MODELS[name]
                assert re.search(r"/resolve/[0-9a-f]{40}/", m.url)
                assert m.format == "onnx" and re.fullmatch("[0-9a-f]{64}", m.sha256 or "")
                assert Path(m.file).parent == Path(key)
        assert not any("qwen" in k for k in tr.MODELS)

    def test_chunk_length_is_written_once_in_the_table(self):
        """AC-5: 区間の長さの数字は表の 1 か所だけ。 # [LOGIC]"""
        tree = ast.parse(Path(tr.__file__).read_text(encoding="utf-8"))
        twenties = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == FIXED_CHUNK_SECONDS]
        assert len(twenties) == 1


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
        moved = {"ModelAsset", "MODELS", "model_dir", "model_path_for_key", "ModelState", "model_state"}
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
    def test_onnx_row_becomes_a_candidate(self, onnx_row, language):
        """[LOGIC]"""
        plan = resolve(Purpose.POST_MEETING, language)
        assert [rec.id for rec in plan.candidates] == [
            onnx_row.id,
            RECOGNIZERS[0 if language == "ja" else 1].id,
            "doggies-speech",
        ]
        assert plan.chosen == onnx_row and plan.model == onnx_row.model

    def test_optional_row_does_not_block_standard(self, onnx_row):
        """[LOGIC]"""
        plan = resolve(
            Purpose.POST_MEETING, "ja", lambda rec: Unready("無い", fetchable=True) if rec == onnx_row else None
        )
        assert plan.chosen == RECOGNIZERS[0]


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
