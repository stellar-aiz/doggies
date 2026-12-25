"""文字起こしの手段の表（認識器の宣言）と、使う手段を決める口（#3169）。

1 行が「実行基盤 × モデル」。会議後の文字起こしで、どの手段をどの順で試すか・区間をどう切るかは、
この表と :func:`resolve` の答えだけで決まる。読み手（会議後の文字起こし、取り込み前の判定、画面の
判定、取得の対象、doctor）は答えを読むだけにし、手段ごとの分岐を書かない。行を足すのに分岐を
書きたくなったら、表の列が足りていない合図として扱う（憲章 4）。

- 要るもの: 実行ファイルは ``runtime`` の名前、モデルファイル（取得元・大きさ・license・形式）は
  :data:`MODELS` の宣言を参照する（#3191）。宣言は実行基盤に依らない。whisper.cpp に固有のもの（実行ファイルの
  固定、言語別の既定、設定の形）だけが ``models/whisper.py`` に残る。
- そろっているかの確認は services が行い、:func:`resolve` に ``unready`` として渡す（:func:`resolve` は
  ファイルも実行ファイルも見ない）。
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from doggies import paths


ModelFormat = Literal["ggml", "onnx"]


@dataclass(frozen=True)
class ModelAsset:
    """モデルのファイル 1 つの宣言（#3191）。どの実行基盤で読むかは表の行が決める。"""

    name: str
    url: str
    file: str
    desc: str
    size: int
    """配布物の正確なバイトサイズ。取得済み判定（:func:`model_state`）の期待値（#1755）。

    取得済みかの判定はバイトサイズで行う（起動のたびに数百 MB〜数 GB を読んでハッシュを計算しない）。モデルを
    追加・更新するときは ``curl -s 'https://huggingface.co/api/models/{repo}?blobs=true'`` の ``siblings[].size``
    から採取する。同じ応答の ``siblings[].lfs.sha256`` が取得したファイルの SHA-256 で、取得のときの照合は
    :attr:`sha256` を宣言したモデルだけが行う（2026-11-14 に Qwen3-ASR・kotoba-v2・large-v3-turbo で、API が
    ``lfs.sha256`` を返すことを確認。#3172）。
    """

    license: str
    """モデル重みの license（SPDX id）。SBOM の正本（#2129）。

    ``scripts/gen_sbom.py`` が ``ast`` で読む。**pin の隣に置く**のが要点で、版を上げる人が
    同じ場所で license も見直す。実測: kotoba 系は HuggingFace の申告が ``apache-2.0``、
    ``ggerganov/whisper.cpp`` 系は ``mit``。
    """

    format: ModelFormat
    """ファイルの形式。whisper.cpp 用は ``ggml``。実行基盤が読める形式かは、表の不変則のテストが確かめる。

    ``scripts/gen_sbom.py`` は定数のキーワード引数しか読まないので、文字列のまま書く。
    """

    sha256: str | None = None
    """取得したファイルの SHA-256（16 進）。あれば取得のときに照合し、合わなければ置かない（#3172）。

    値は :attr:`size` と同じ API 応答の ``siblings[].lfs.sha256`` で、取得したファイルから計算した値とも一致させる。
    宣言するときは URL を同じ commit に固定する（``resolve/<commit>/``）。既存の whisper.cpp 用の 7 種は宣言しない
    （取得元を ``resolve/main/`` のまま固定していないので、上流が差し替えると取得できなくなる）。
    ``scripts/gen_sbom.py`` が SBOM の ``hashes`` に載せる。
    """


#: モデルのファイルの宣言（#3191）。``scripts/gen_sbom.py`` が ``ModelAsset(...)`` の dict リテラルとして ast で読む。
MODELS: dict[str, ModelAsset] = {
    "kotoba-v2": ModelAsset(
        name="Kotoba-Whisper V2.0 Q5",
        url="https://huggingface.co/kotoba-tech/kotoba-whisper-v2.0-ggml/resolve/main/ggml-kotoba-whisper-v2.0-q5_0.bin",
        file="ggml-kotoba-whisper-v2.0-q5_0.bin",
        license="Apache-2.0",
        desc="日本語特化、高精度（CER 13.0%）、高速、量子化版",
        size=537819875,
        format="ggml",
    ),
    "kotoba-v2-full": ModelAsset(
        name="Kotoba-Whisper V2.0",
        url="https://huggingface.co/kotoba-tech/kotoba-whisper-v2.0-ggml/resolve/main/ggml-kotoba-whisper-v2.0.bin",
        file="ggml-kotoba-whisper-v2.0.bin",
        license="Apache-2.0",
        desc="日本語特化、高精度、フル精度版（1.4GB）",
        size=1519521155,
        format="ggml",
    ),
    "large-v3-turbo": ModelAsset(
        name="Whisper Large V3 Turbo",
        url="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin",
        file="ggml-large-v3-turbo.bin",
        license="MIT",
        desc="多言語対応、高精度、中速（1.6GB）",
        size=1624555275,
        format="ggml",
    ),
    "small": ModelAsset(
        name="Whisper Small",
        url="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin",
        file="ggml-small.bin",
        license="MIT",
        desc="軽量、中精度、高速（466MB）",
        size=487601967,
        format="ggml",
    ),
    "medium": ModelAsset(
        name="Whisper Medium",
        url="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-medium.bin",
        file="ggml-medium.bin",
        license="MIT",
        desc="汎用、高精度、中速（1.5GB）",
        size=1533763059,
        format="ggml",
    ),
    # 速さを優先する PC 向けの選択肢（#2993。会議後の文字起こしの行は #3176 で、
    # 会議中の文字起こしは #3185 で外した）。音声を読む部分が kotoba-v2 より小さく、
    # ファイルの大きさは kotoba-v2 と同じくらい。
    "medium-q5_0": ModelAsset(
        name="Whisper Medium Q5",
        url="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-medium-q5_0.bin",
        file="ggml-medium-q5_0.bin",
        license="MIT",
        desc="汎用、速さ優先、量子化版（540MB）",
        size=539212467,
        format="ggml",
    ),
    "large-v3": ModelAsset(
        name="Whisper Large V3",
        url="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3.bin",
        file="ggml-large-v3.bin",
        license="MIT",
        desc="汎用最高精度、低速（2.9GB）",
        size=3095033483,
        format="ggml",
    ),
    "haas-ja-v1.5-int8-config.json": ModelAsset(
        name="Haas-ja v1.5 INT8 / config.json",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/config.json",
        file="haas-ja-v1.5-int8/config.json",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=829,
        format="onnx",
        sha256="e3ccbbed7eb0e69088bfe80bf33a5daa1784875af8fda99095614c22bcd5c7b9",
    ),
    "haas-ja-v1.5-int8-decoder_joint.onnx": ModelAsset(
        name="Haas-ja v1.5 INT8 / decoder_joint.onnx",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/decoder_joint.onnx",
        file="haas-ja-v1.5-int8/decoder_joint.onnx",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=7893705,
        format="onnx",
        sha256="4b3e45d2570df3050f403e4394738910d6ee91c252701e2c87ff82712adfa871",
    ),
    "haas-ja-v1.5-int8-decoder_step.onnx": ModelAsset(
        name="Haas-ja v1.5 INT8 / decoder_step.onnx",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/decoder_step.onnx",
        file="haas-ja-v1.5-int8/decoder_step.onnx",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=25046229,
        format="onnx",
        sha256="37b3ee9e7b6b122ec78921d335aac36974c71e1d189db7bc16bc3fc5013581ea",
    ),
    "haas-ja-v1.5-int8": ModelAsset(
        name="Haas-ja v1.5 INT8",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/encoder.onnx",
        file="haas-ja-v1.5-int8/encoder.onnx",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=1046376,
        format="onnx",
        sha256="b273cdd8d185dfcac1814fde5bf7065af3f0f98fd699ddc6eb796c31fbbd80a1",
    ),
    "haas-ja-v1.5-int8-encoder_weights.bin": ModelAsset(
        name="Haas-ja v1.5 INT8 / encoder_weights.bin",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/encoder_weights.bin",
        file="haas-ja-v1.5-int8/encoder_weights.bin",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=655100928,
        format="onnx",
        sha256="5bdc29727071800d5164282b04024703d8bda5e4eeae5b8d5db9a57f3fc9072d",
    ),
    "haas-ja-v1.5-int8-mel_filterbank.f32": ModelAsset(
        name="Haas-ja v1.5 INT8 / mel_filterbank.f32",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/mel_filterbank.f32",
        file="haas-ja-v1.5-int8/mel_filterbank.f32",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=131584,
        format="onnx",
        sha256="eb5cf9eb93b8038062ebc849b14ec85098abe1c915bc22262be8ad336bcf563a",
    ),
    "haas-ja-v1.5-int8-mel_window.f32": ModelAsset(
        name="Haas-ja v1.5 INT8 / mel_window.f32",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/mel_window.f32",
        file="haas-ja-v1.5-int8/mel_window.f32",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=1600,
        format="onnx",
        sha256="6a66c2c694505b41b8987c4885a618e1a32612b43a4935a208a3c9c956b22d02",
    ),
    "haas-ja-v1.5-int8-tokenizer.json": ModelAsset(
        name="Haas-ja v1.5 INT8 / tokenizer.json",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/tokenizer.json",
        file="haas-ja-v1.5-int8/tokenizer.json",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=405686,
        format="onnx",
        sha256="84b89b105a1fad5df41331da14326f3edb80ecb9970a9bda5f1892b5c278a832",
    ),
    "haas-ja-v1.5-int8-vocab.json": ModelAsset(
        name="Haas-ja v1.5 INT8 / vocab.json",
        url="https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX/resolve/c456bae7792f550169e40c6141ce311f112795c7/Haas-ja-v1.5-int8/vocab.json",
        file="haas-ja-v1.5-int8/vocab.json",
        license="Apache-2.0",
        desc="Haas-ja v1.5 INT8 の必須ファイル",
        size=23661,
        format="onnx",
        sha256="156c91933e9297a962ace483cf6a82af744e973c68ed6087b9b283ea0ed5c0d0",
    ),
    "parakeet-tdt-0.6b-v2-int8-config.json": ModelAsset(
        name="Parakeet TDT 0.6B v2 INT8 / config.json",
        url="https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx/resolve/13288b36e8b7a7e90d46f10cae60d9c5ec7b1d45/config.json",
        file="parakeet-tdt-0.6b-v2-int8/config.json",
        license="CC-BY-4.0",
        desc="Parakeet TDT 0.6B v2 INT8 の必須ファイル",
        size=221,
        format="onnx",
        sha256="eaab520009b972fb278a2ecdadb80661031aac7d14cda8b23b6a89eefe1ddd1c",
    ),
    "parakeet-tdt-0.6b-v2-int8-decoder_joint-model.int8.onnx": ModelAsset(
        name="Parakeet TDT 0.6B v2 INT8 / decoder_joint-model.int8.onnx",
        url="https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx/resolve/13288b36e8b7a7e90d46f10cae60d9c5ec7b1d45/decoder_joint-model.int8.onnx",
        file="parakeet-tdt-0.6b-v2-int8/decoder_joint-model.int8.onnx",
        license="CC-BY-4.0",
        desc="Parakeet TDT 0.6B v2 INT8 の必須ファイル",
        size=9716793,
        format="onnx",
        sha256="097d6c656ab40d266b8030c369a4d836934cb7f3aaea7b8827a37784a1b6ee19",
    ),
    "parakeet-tdt-0.6b-v2-int8": ModelAsset(
        name="Parakeet TDT 0.6B v2 INT8",
        url="https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx/resolve/13288b36e8b7a7e90d46f10cae60d9c5ec7b1d45/encoder-model.int8.onnx",
        file="parakeet-tdt-0.6b-v2-int8/encoder-model.int8.onnx",
        license="CC-BY-4.0",
        desc="Parakeet TDT 0.6B v2 INT8 の必須ファイル",
        size=636386400,
        format="onnx",
        sha256="4aa078000b297e76b2620d1d07becfb1fd612971845fd3e27fcca35e9114d89d",
    ),
    "parakeet-tdt-0.6b-v2-int8-vocab.txt": ModelAsset(
        name="Parakeet TDT 0.6B v2 INT8 / vocab.txt",
        url="https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx/resolve/13288b36e8b7a7e90d46f10cae60d9c5ec7b1d45/vocab.txt",
        file="parakeet-tdt-0.6b-v2-int8/vocab.txt",
        license="CC-BY-4.0",
        desc="Parakeet TDT 0.6B v2 INT8 の必須ファイル",
        size=9384,
        format="onnx",
        sha256="ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d",
    ),
}

ModelLoader = Literal["haas", "parakeet"]


@dataclass(frozen=True)
class ModelBundle:
    """製品が知る読み込み方式とファイルキーの静的な宣言。配布対象と端末上の配置は含めない。"""

    loader: ModelLoader
    files: tuple[str, ...]


MODEL_BUNDLES = {
    "haas-ja-v1.5-int8": ModelBundle(
        loader="haas",
        files=(
            "haas-ja-v1.5-int8-config.json",
            "haas-ja-v1.5-int8-decoder_joint.onnx",
            "haas-ja-v1.5-int8-decoder_step.onnx",
            "haas-ja-v1.5-int8",
            "haas-ja-v1.5-int8-encoder_weights.bin",
            "haas-ja-v1.5-int8-mel_filterbank.f32",
            "haas-ja-v1.5-int8-mel_window.f32",
            "haas-ja-v1.5-int8-tokenizer.json",
            "haas-ja-v1.5-int8-vocab.json",
        ),
    ),
    "parakeet-tdt-0.6b-v2-int8": ModelBundle(
        loader="parakeet",
        files=(
            "parakeet-tdt-0.6b-v2-int8-config.json",
            "parakeet-tdt-0.6b-v2-int8-decoder_joint-model.int8.onnx",
            "parakeet-tdt-0.6b-v2-int8",
            "parakeet-tdt-0.6b-v2-int8-vocab.txt",
        ),
    ),
}


def resolve_model_bundle(key: str) -> ModelBundle:
    """モデル ID（主ファイルのキー）に対応する実行定義を返す。未知の ID は推測しない。"""
    return MODEL_BUNDLES[key]


# 標準配布の対象だけを明示する。部品表もこの宣言と MODEL_BUNDLES を静的に読む。
STANDARD_MODEL_IDS = ("haas-ja-v1.5-int8", "parakeet-tdt-0.6b-v2-int8")
STANDARD_FILES = {key: resolve_model_bundle(key).files for key in STANDARD_MODEL_IDS}


def model_dir() -> Path:
    """モデルのファイルの置き場 ``~/.doggies/models``（#68）。doggies が置く物は ``~/.doggies`` の下にそろえる。"""
    return paths.models_dir()


def legacy_model_dir() -> Path:
    """#68 より前の置き場 ``~/.local/share/whisper-cpp/models``（whisper.cpp 時代の名前）。

    読むのは、ここにあるモデルを :func:`model_dir` へ移す処理（``shepherd setup``）だけ。取り直しを避けるため、
    照合してから移す。新しく置くことはない。
    """
    return Path.home() / ".local" / "share" / "whisper-cpp" / "models"


def model_path_for_key(key: str) -> Path:
    """モデルキー → モデルのファイルの置き場。"""
    return model_dir() / MODELS[key].file


class ModelState(StrEnum):
    """モデルのファイルの取得状態（#1755）。"""

    READY = "ready"
    MISSING = "missing"
    INCOMPLETE = "incomplete"


@lru_cache(maxsize=64)
def _digest(path: Path, stat_key: tuple[int, ...]) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def model_state(model: ModelAsset, path: Path) -> ModelState:
    """標準モデルはサイズと内容を照合。更新されていないファイルの再読込を避ける。"""
    try:
        info = path.stat()
        if not path.is_file() or info.st_size != model.size:
            return ModelState.INCOMPLETE
        if (
            model.format == "onnx"
            and model.sha256
            and _digest(path, (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)) != model.sha256
        ):
            return ModelState.INCOMPLETE
    except FileNotFoundError:
        return ModelState.MISSING
    except OSError:
        return ModelState.INCOMPLETE
    return ModelState.READY


def asset_problem(model_path: Path, model: ModelAsset, *, language: str, model_key: str, recovery: str) -> str | None:
    """会議後認識とライブ認識の両方で、欠損と破損に同じ根拠を添える。"""
    state = model_state(model, model_path)
    if state is ModelState.READY:
        return None
    context = f"  解決言語: {language}\n  モデルキー: {model_key}\n  状態: {state}"
    if state is ModelState.MISSING:
        return f"音声認識モデルが未ダウンロードです: {model.name}\n{context}\n  期待パス: {model_path}\n{recovery}"
    return (
        f"音声認識モデルのファイルが壊れています（ダウンロードが途中で切れています）: {model.name}\n"
        f"{context}\n"
        f"  パス: {model_path}\n"
        f"  期待サイズ: {model.size:,} バイト / 実際: {model_path.stat().st_size:,} バイト\n"
        f"{recovery}（手動での削除は不要です）。"
    )


class Purpose(StrEnum):
    """手段を使う場面。会議後の文字起こしだけ（会議中の文字起こしは #3185 で外した）。"""

    POST_MEETING = "post_meeting"


#: 固定の区間の長さ（秒）。長さの数字を選び直しても欠落は解決しない（#2990）。
FIXED_CHUNK_SECONDS = 20

ChunkingKind = Literal["fixed", "snap_to_silence"]


@dataclass(frozen=True)
class Chunking:
    """録音を区間に切る方法（表の列。#3175）。

    - ``fixed``: ``seconds`` ごとに切る（重なりなし）。
    - ``snap_to_silence``: 録音の全体を区間で覆い、切る位置だけいちばん静かな所に寄せる。1 区間は ``seconds`` まで。
      何も飛ばさない。切る位置の決め方は :func:`quietest_bounds`（音の大きさだけで決める。モデルは使わない）。
    """

    kind: ChunkingKind
    seconds: int


FIXED_20 = Chunking("fixed", FIXED_CHUNK_SECONDS)
#: 上限 25 秒（CTO 決定 2026-11-14。上限 20 秒は無音だけの区間から語が出た、30 秒は小さい声が抜けた。#3175）。
SNAP_25 = Chunking("snap_to_silence", 25)

#: 音の大きさを測る枠の長さ（ミリ秒）と、前後で均す枠の数（#3175 の計測と同じ。16 kHz なら 1 枠 512 標本）。
QUIET_FRAME_MS = 32
QUIET_SMOOTH_FRAMES = 7
#: 末尾の運用上の下限（品質保証の境界ではない）。全体がこれより短い録音はそのまま1区間にする（#3290）。
QUIET_MIN_TAIL_MS = 300
#: 切る位置の規則の版。規則を変えたら上げる（途中結果の使い回しの判定に入る）。
QUIET_RULE = "quietest-int-v2"


def quiet_frame_samples(rate: int) -> int:
    """音の大きさを測る 1 枠の標本数（チャンネルあたり）。枠は秒で決めるので、サンプルレートによらず同じ規則で動く。"""
    return max(1, rate * QUIET_FRAME_MS // 1000)


def frame_loudness(pcm: bytes, channels: int, frame_samples: int) -> Any:
    """16 bit の PCM（枠の境目で始まる）を、枠ごとの音の大きさ（全チャンネルの標本の二乗和。int64）にする。

    整数だけで計算する（どの PC でも同じ値になる）。端の欠けた枠は数えない（呼び出し側が枠の境目で区切って渡す）。
    """
    import numpy as np

    samples = np.frombuffer(pcm, dtype="<i2").astype(np.int64)
    width = frame_samples * channels
    count = len(samples) // width
    framed = samples[: count * width].reshape(count, width)
    return (framed * framed).sum(axis=1)


def smooth_loudness(loudness: Any | None) -> Any | None:
    """境界計算の共通の平滑化。呼び出し側は必要な前後の枠をそろえる。"""
    import numpy as np

    if loudness is None or not len(loudness):
        return None
    values = np.asarray(loudness, dtype=np.int64)
    half = QUIET_SMOOTH_FRAMES // 2
    return np.convolve(values, np.ones(QUIET_SMOOTH_FRAMES, dtype=np.int64), mode="full")[half : half + len(values)]


def quietest_cut(start: int, rate: int, chunking: Chunking, smoothed: Any | None, first_frame: int = 0) -> int:
    """1区間の終端。first_frameは部分読み取りの最初の32ms枠（録音全体の座標）。"""
    import numpy as np

    cap, frame = chunking.seconds * rate, quiet_frame_samples(rate)
    if cap <= 0:
        raise ValueError("区間の上限が0以下です")
    lo, hi = start + cap // 2, start + cap
    cut = hi
    if smoothed is not None:
        f0, f1 = -(-lo // frame) - first_frame, min(hi // frame - first_frame, len(smoothed))
        if f0 >= 0 and f1 > f0:
            window = smoothed[f0:f1]
            f = first_frame + f0 + len(window) - 1 - int(np.argmin(window[::-1]))
            cut = f * frame + frame // 2
    return max(lo, min(cut, hi))


def quietest_bounds(frames: int, rate: int, chunking: Chunking, loudness: Any | None) -> list[tuple[int, int]]:
    """録音（``frames`` 標本）を、隙間も重なりも無く区間で覆う境界（#3175）。

    各区間は上限（``chunking.seconds``）以内。枠ごとの音の大きさ（:func:`frame_loudness` の値を並べたもの）を
    前後 :data:`QUIET_SMOOTH_FRAMES` 枠の和で均し、区間の始点から上限の半分〜上限の範囲で、均した値がいちばん小さい
    枠（同じ値なら後ろ）の真ん中で切る。残りが上限以下なら、それを最後の区間にする。``loudness`` が無ければ
    （音の大きさを測れなかった）上限で切る。末尾が300ms未満になるときだけ、最後の境界を前へ動かす（#3290）。
    分割時の残りは必ず上限超なので、直前区間と末尾の統合はできない。上限以下の録音はもともと1区間になる。
    補正部分は静かさより末尾下限を優先する。整数だけで計算するので、同じ録音からは必ず同じ境界が決まる。
    """
    cap = chunking.seconds * rate
    if cap <= 0:
        # 上限が 0 だと切る位置が進まない（サンプルレートが 0 の壊れた WAV など）。固定の切り方と同じく例外にする。
        raise ValueError(f"区間の上限が 0 以下です（{chunking.seconds} 秒 × {rate} Hz）")
    smoothed = smooth_loudness(loudness)
    minimum_tail = (rate * QUIET_MIN_TAIL_MS + 999) // 1000
    bounds: list[tuple[int, int]] = []
    start = 0
    while frames - start > cap:
        cut = quietest_cut(start, rate, chunking, smoothed)
        if frames - cut < minimum_tail:
            cut = frames - minimum_tail
        bounds.append((start, cut))
        start = cut
    if frames > 0:
        bounds.append((start, frames))
    return bounds


def has_link(path: Path) -> bool:
    """追加資産はホーム配下の中間リンクも許可しない。"""
    home = Path.home()
    return any(p.is_symlink() or p.is_junction() for p in (path, *path.parents) if home in p.parents)


@dataclass(frozen=True)
class TranscriptionModel:
    """1 回の認識計画で確定した版。ファイルの状態は読み込み直前にも調べる。"""

    id: str
    name: str
    revision: str
    loader: ModelLoader
    languages: frozenset[str] | None
    primary: Path
    assets: tuple[tuple[Path, ModelAsset], ...]
    recovery: Unready
    exclusive_files: bool = False

    def __post_init__(self) -> None:
        if not any(path == self.primary for path, _ in self.assets):
            raise ValueError("必須資産に主ファイルが含まれていません。")

    @property
    def primary_file(self) -> str:
        """記録にはホームディレクトリを含まない資産名を使う。"""
        return next(asset.file for path, asset in self.assets if path == self.primary)

    @property
    def paths(self) -> tuple[Path, ...]:
        return tuple(path for path, _ in self.assets)

    def unready(self, language: str) -> Unready | None:
        if self.languages is not None and language not in self.languages:
            return Unready("会議の言語に対応していません。" + self.recovery.reason, fetchable=False)
        try:
            for path, asset in self.assets:
                if self.exclusive_files and (has_link(path) or path.stat().st_nlink != 1):
                    return self.recovery
                problem = asset_problem(
                    path, asset, language=language, model_key=self.id, recovery=self.recovery.reason
                )
                if problem:
                    return self.recovery if self.exclusive_files else Unready(problem, self.recovery.fetchable)
        except OSError:
            return self.recovery
        return None

    def is_ready(self, language: str) -> bool:
        return self.unready(language) is None


@dataclass(frozen=True)
class Recognizer:
    """文字起こしの手段 1 つ（表の 1 行）。"""

    runtime: str
    """実行基盤。実行ファイルの名前で、services 側の差し込み（``file_transcription._RUNTIMES``）のキー。"""
    model: str | None
    """標準または追加の文字起こしモデルの ID。OS 内蔵の認識はモデルファイルを持たないので ``None``。"""
    languages: frozenset[str] | None
    """扱える言語（ISO 639-1）。``None`` は言語を問わない。"""
    purposes: frozenset[Purpose]
    chunking: Chunking
    """区間の切り方。録音 1 本に使うのは、そろっている先頭の行の切り方（:attr:`Plan.chunking`）。"""

    required: bool = False
    """先頭候補が準備できないとき、後続の救済手段だけで準備済みと判定しない。"""

    resolved: TranscriptionModel | None = field(default=None, compare=False)
    """実行計画で確定する。表の宣言と OS の内蔵認識には紐づけない。"""

    def __post_init__(self) -> None:
        if self.resolved and self.model != self.resolved.id:
            raise ValueError("認識器と文字起こしモデルの ID が一致しません。")

    @property
    def id(self) -> str:
        return self.runtime if self.model is None else f"{self.runtime}:{self.model}"


_POST = frozenset({Purpose.POST_MEETING})
RECOGNIZERS: tuple[Recognizer, ...] = (
    Recognizer("onnxruntime", "haas-ja-v1.5-int8", frozenset({"ja"}), _POST, SNAP_25, required=True),
    Recognizer("onnxruntime", "parakeet-tdt-0.6b-v2-int8", frozenset({"en"}), _POST, SNAP_25, required=True),
    Recognizer("doggies-speech", None, frozenset({"ja", "en"}), _POST, FIXED_20),
)


@dataclass(frozen=True)
class FileRun:
    """保存済み音声の転写 1 回の結果と、そのときの観測値（#2954）。どの実行基盤もこの形で返す（#3191）。

    呼び出し側（区間ごとの観測）が、どの engine をどのスレッド数で動かし、whisper-cli が何に時間を
    使ったか（stderr の時間の内訳）を受け取るための戻り値。転写の仕方は変えない。
    """

    text: str | None
    engine: str
    threads: int | None = None
    #: 子プロセスの優先度（#2987）。下げられたら ``below_normal``、下げようとして失敗したら
    #: ``lower_failed``、下げる前に子が終わっていたら ``already_exited``（#3045）。
    #: ``default`` は優先度を下げていない（#2987 より前の版・起動前の失敗）。
    priority: str = "default"
    returncode: int | None = None
    stderr: bytes = b""
    #: 計算時間の内訳（``<name>_ms``）を結果として返す実行基盤の値（ONNX Runtime）。whisper-cli は
    #: stderr から読むので ``None``。
    timings_ms: dict[str, float] | None = None
    #: doggies の処理の中で動かした実行基盤が、その転写に使った CPU 時間（プロセス全体の差。#3170）。
    #: 子プロセスで動かす実行基盤は呼び出し側が子の CPU 時間を測るので ``None``。
    cpu_s: float | None = None
    #: その転写をした行のモデルのキー（:attr:`Recognizer.model`。OS 内蔵の認識は ``None``）。区間の記録が、録音 1 本を
    #: 代表する行ではなく、実際に処理した手段のモデルを残すために使う（#3217）。
    model: str | None = None
    #: 区間の一部だけを認識できた本文（#3507）。分割再試行で片側だけ成功したときに限り、``text`` は ``None`` の
    #: まま、ここに成功した側の本文を入れる。``text`` は「区間全体を認識できた本文」だけを表すので、``text`` を読む
    #: 所（次の手段へ進むか・遅延文字起こしの候補・区間の保存）は、これを失敗として扱う。読むのは会議後の議事録の
    #: 材料を作る所だけ。
    partial: str | None = None


@dataclass(frozen=True)
class Unready:
    """そろっていない理由。services が既存の文面（何が無いか＋取得方法）で組み立てる。"""

    reason: str
    fetchable: bool
    """doggies が取得方法を案内できるか。OS 内蔵の認識は案内できるものが無いので ``False``。"""


@dataclass(frozen=True)
class Dropped:
    """候補から外した行と、その理由。"""

    recognizer: Recognizer
    reason: Literal["language"]
    """``language`` = 扱える言語に会議の言語が無い。"""


@dataclass(frozen=True)
class Plan:
    """:func:`resolve` の答え。"""

    purpose: Purpose
    language: str
    candidates: tuple[Recognizer, ...]
    """試す順。そろっているかを問わない（そろっていない手段は、試した時点で失敗する。いまの動きのまま）。"""
    unready: tuple[tuple[Recognizer, Unready], ...]
    """``candidates`` のうち、そろっていないものと理由。"""
    dropped: tuple[Dropped, ...]

    @property
    def chosen(self) -> Recognizer | None:
        """そろっている先頭の手段。1 つもそろっていなければ ``None``。"""
        missing = {rec for rec, _ in self.unready}
        if self.candidates and self.candidates[0].required and self.candidates[0] in missing:
            return None
        return next((rec for rec in self.candidates if rec not in missing), None)

    @property
    def model(self) -> str | None:
        """録音 1 本を代表する行（:attr:`chunking` と同じ行）のモデルのキー（#3217）。

        そろっている先頭の行（:attr:`chosen`）、無ければ候補の先頭の行のもの。OS 内蔵の認識はモデルを持たないので
        ``None``。
        """
        return (self.chosen or self.candidates[0]).model

    @property
    def resolved(self) -> TranscriptionModel | None:
        return (self.chosen or self.candidates[0]).resolved

    @property
    def chunking(self) -> Chunking:
        """録音 1 本の切り方。そろっている先頭の行（:attr:`chosen`）のもの（#3175）。

        区間は録音 1 本で 1 回決め、区間ごとに候補の順で試す。そろっていない行（Windows の OS 内蔵の認識など）は
        先頭にあっても使われないので、その切り方では決めない。1 つもそろっていなければ候補の先頭のもの。
        """
        return (self.chosen or self.candidates[0]).chunking


def resolve(
    purpose: Purpose,
    language: str,
    unready: Callable[[Recognizer], Unready | None] = lambda _: None,
    *,
    selected: str = "",
    resolve_model: Callable[[str], TranscriptionModel | None] | None = None,
) -> Plan:
    """用途と言語から、試す手段の順と、外した手段・その理由を返す。

    候補は表の順に並べ、会議の言語を扱えない行を外す。OS では分けない。設定（``whisper.model``）は会議後の
    文字起こしの手段を変えない（#3176）。
    ``unready`` は services が渡す、そろっているかの確認。省くと、すべてそろっているとみなす。
    """
    rows = [rec for rec in RECOGNIZERS if purpose in rec.purposes]
    candidates: list[Recognizer] = []
    dropped: list[Dropped] = []
    for rec in rows:
        if rec.languages is None or language in rec.languages:
            key = selected if selected and rec.required else rec.model
            if key and resolve_model:
                rec = replace(rec, model=key, resolved=resolve_model(key))
            elif key != rec.model:
                rec = replace(rec, model=key)
            candidates.append(rec)
        else:
            dropped.append(Dropped(rec, "language"))
    missing = [(rec, found) for rec in candidates if (found := unready(rec)) is not None]
    return Plan(purpose, language, tuple(candidates), tuple(missing), tuple(dropped))
