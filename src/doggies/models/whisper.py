"""whisper.cpp に固有の定義と、利用者の whisper の設定。

モデルのファイルの宣言（:data:`~doggies.models.transcription.MODELS`）は実行基盤に依らないので
``models/transcription.py`` にある（#3191）。ここには whisper.cpp だけの決まり（実行ファイルの固定、
言語別の既定、設定の形）を置く。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

from doggies import paths
from doggies.models.transcription import MODELS, Model, model_dir, model_path_for_key


REPO_ROOT = paths.resolve_repo_root()


#: ``whisper.model`` に書ける値（設定の形）。whisper.cpp 用（``ggml``）のモデルを宣言の並びで並べる。
#: 会議後の文字起こしの表からは whisper-cli の行を外した（#3176）ので、宣言から作る。会議中の文字起こしも外した
#: （#3185）ので、いま読むのは ``deps ensure --model`` と、呼ばれなくなった会議中のエンジン（後続の PR で外す）だけ。
MODEL_KEYS: list[str] = [key for key, model in MODELS.items() if model.format == "ggml"]

# 文字起こし言語ごとの既定モデル（#860）。``whisper.model`` が未指定 /
# language-map に当該言語キーが無いときの解決に使う。既定セットアップはこれを取得しない（#2050、#3176、#3185）。
LANGUAGE_DEFAULT_MODELS: dict[str, str] = {"ja": "kotoba-v2"}

# どの言語別既定にも該当しない未知言語の最終フォールバック。多言語モデルを選ぶ。
FALLBACK_MODEL = "large-v3-turbo"


def whisper_bin_dir() -> Path:
    """doggies が展開する whisper.cpp 実行ファイルの置き場（``model_dir`` と同じ親の下）。

    macOS / Linux では whisper.cpp はパッケージマネージャ（brew）で入るため、ここは
    通常空のままで PATH 側が使われる。Windows には同等の導線が無いので
    ``doggies shepherd setup`` が公式リリース zip をここへ展開する（#1478）。
    """
    return model_dir().parent / "bin"


# Windows 用 whisper.cpp 実行ファイルの取得元（#1478）。ggml モデルと同じく runtime DL
# なので、リリース版を pin して SHA256 で検証する（配布物の差し替えを黙って受け入れない）。
# 1 つの zip に whisper-cli.exe（システム音声経路）と whisper-stream.exe + SDL2.dll
# （マイク経路）の両方が入るため、Windows の STT 実行系はこれ 1 本で揃う。
WHISPER_CPP_TAG = "v1.9.1"
WHISPER_CPP_WINDOWS_ASSET = "whisper-bin-x64.zip"
WHISPER_CPP_WINDOWS_URL = (
    f"https://github.com/ggml-org/whisper.cpp/releases/download/{WHISPER_CPP_TAG}/{WHISPER_CPP_WINDOWS_ASSET}"
)
WHISPER_CPP_WINDOWS_SHA256 = "7d8be46ecd31828e1eb7a2ecdd0d6b314feafd82163038ab6092594b0a063539"


@dataclass
class WhisperConfig:
    """Whisper-related fields inside :class:`doggies.models.settings.Settings`.

    Persisted as the ``whisper`` section of ``~/.doggies/config/settings.json``
    (user layer). Individual projects / orgs rarely need to override these.
    """

    model: dict[str, str] = field(default_factory=dict)
    """言語別のモデル指定。ISO 639-1 言語コード (+ 任意の ``"__default__"``) → モデルキー。

    例: ``{"ja": "kotoba-v2", "__default__": "large-v3-turbo"}``。空なら言語別既定
    (:data:`LANGUAGE_DEFAULT_MODELS`) に委ねる。

    **かつては ``str`` も受けていたが撤去した（#2086）。** 旧形式の str は
    :meth:`resolve_model_key` が**値を一切見ない**仕様で（言語別既定に委ねる。#860。
    kotoba 等の日本語特化モデルを非日本語の転写に流して劣化させないため）、
    「書けるが効かない」フィールドになっていた。読み取りは引き続き str を受理するが
    （``_parse_whisper``）、空 dict に畳んで保存時に書き戻さない。
    """
    system_audio: bool = True

    def resolve_model_key(self, language: str) -> str:
        """文字起こし言語 → 使用するモデルのキー（:data:`MODEL_KEYS` の 1 つ）を解決する（#860）。

        解決順序:

        ``model[language]`` → ``model["__default__"]``
        → ``LANGUAGE_DEFAULT_MODELS[language]`` → ``FALLBACK_MODEL``

        解決したキーが :data:`MODEL_KEYS` に無い（typo 等）場合は ``FALLBACK_MODEL`` に丸める。
        """
        key = self.model.get(language) or self.model.get("__default__")
        key = key or LANGUAGE_DEFAULT_MODELS.get(language) or FALLBACK_MODEL
        return key if key in MODEL_KEYS else FALLBACK_MODEL

    def model_for_language(self, language: str) -> Model:
        return MODELS[self.resolve_model_key(language)]

    def model_path(self, language: str) -> Path:
        return model_path_for_key(self.resolve_model_key(language))


def swift_systap_binary_path() -> Path:
    """macOS の ``doggies-systap``（``swift/`` の ScreenCaptureKit ビルド）を指す。

    ``make systap`` がリポ内に ``.app`` バンドルを作り、editable install 前提でそれを
    直接参照する。**この関数は OS を問わず常に Swift 成果物を指す**: ``swift/`` の
    ソースとビルド物を突き合わせる ``services/swift_binaries.py`` は、動作中の OS が
    何であれこちらを見る必要がある。
    """
    return (
        REPO_ROOT
        / "swift"
        / "doggies-systap"
        / ".build"
        / "release"
        / "doggies-systap.app"
        / "Contents"
        / "MacOS"
        / "doggies-systap"
    )


def systap_binary_path() -> Path:
    """Return the path to *this platform's* ``doggies-systap`` binary.

    同じ役割・同じ stdout 契約のバイナリが 2 実装ある（詳細は CLAUDE.md の
    「システムオーディオキャプチャ」節。#1478）。Windows は CI が ``vendor/`` へ置いた
    同梱物を優先し、無ければローカル ``cargo build --release`` の成果物へ落とす
    （実機で手元ビルドを回す唯一の導線）。

    存在しない場合もパスを返す（呼び出し側が ``exists()`` で判定し、エラー文言に使う）。
    """
    if sys.platform != "win32":
        return swift_systap_binary_path()
    bundled = REPO_ROOT / "vendor" / "doggies-systap" / "doggies-systap.exe"
    if bundled.exists():
        return bundled
    return REPO_ROOT / "rust" / "doggies-systap" / "target" / "release" / "doggies-systap.exe"
