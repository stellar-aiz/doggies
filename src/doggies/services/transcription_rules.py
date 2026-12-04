"""どの実行基盤にも共通の、文字起こしの決まり（#3191）。

ライブ文字起こしを取り除く #3185 のあとは、使う側が ``file_transcription`` だけになるので、そこへ畳み込む。
それまでは ``services/whisper.py``（ライブの経路）と ``services/file_transcription.py``（会議後の経路）の両方が
使うので、どちらも import しない葉のモジュールに置く（会議後の経路が whisper.cpp 用のモジュールを読まないように。
#3191、#3176）。whisper.cpp の標準出力に固有の規則は ``services/whisper.py`` に置く。

- 認識器の出力の整形: 端末の色の符号を落とす、無音の注記行を見分ける、保存済み音声の本文を取り出す、
  特殊トークン（``<|endoftext|>`` など）を取り除く
- 保存済み音声の転写 1 本の時間の上限と、スレッド数（利用者の操作に譲る。#2987）
- モデルのファイルがそろっているかの確認（欠けていれば導線つきの :class:`AudioSourceUnavailable`）
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from doggies.domain.shepherd.ports import AudioSourceUnavailable
from doggies.models.transcription import Model, ModelState, model_state


ANSI_RE = re.compile(r"\033\[[0-9;]*[a-zA-Z]")


def clean_line(s: str) -> str:
    return ANSI_RE.sub("", s).strip()


def is_bracketed_marker(line: str) -> bool:
    """``[BLANK_AUDIO]`` / ``(音楽)`` のような、発話でない注記行か。

    whisper は無音・環境音の区間にこの形の行を吐く。live（``whisper.is_noise``）でも
    ファイル一括転写（:func:`file_body`）でも一律に捨ててよい唯一の規則なので、
    両者の共有述語として切り出してある。
    """
    return (line.startswith("(") and line.endswith(")")) or (line.startswith("[") and line.endswith("]"))


def file_body(text: str) -> str | None:
    """保存済み音声の転写結果から本文を取り出す。空なら ``None``。

    時刻を出さない指定なのでほぼ本文だけだが、無音区間の注記行だけは落とす。live の ``is_noise`` は
    3 文字以下・相槌も捨てるので、全文が要るここでは使わない。whisper-cli と transcribe.cpp（#3170）の
    出力を同じ形に揃えるため、両方がこれを通す。whisper.cpp の標準出力に固有の診断の行の除外は、
    ``services/whisper.py`` が先に行う（transcribe.cpp の本文には掛けない。#3176）。
    """
    lines = [clean_line(raw) for raw in text.splitlines()]
    body = "\n".join(line for line in lines if line and not is_bracketed_marker(line))
    return body or None


#: 認識器が本文に混ぜる特殊トークン（``<|endoftext|>`` など、山括弧と縦棒で囲まれた目印。#3172）。
_SPECIAL_TOKEN = r"<\|[^|<>\s]{1,64}\|>"
SPECIAL_TOKEN_RE = re.compile(_SPECIAL_TOKEN)
#: 空白（改行は含めない）だけを挟んで続く目印の並びと、その前後の空白。取り除いた跡に空白が 2 つ続かないよう、
#: まとめて置き換える。
_SPECIAL_TOKEN_RUN_RE = re.compile(rf"([ \t]*){_SPECIAL_TOKEN}(?:[ \t]*{_SPECIAL_TOKEN})*([ \t]*)")
#: 本文の終わりの目印。この後ろはモデルが終わりを越えて書いた、録音と無関係な文なので捨てる（#3163 の実測）。
END_OF_TEXT = "<|endoftext|>"


def strip_special_tokens(text: str) -> tuple[str, list[str], int]:
    """本文から特殊トークンを取り除く。本文、取り除いた目印の名前（出た順）、終わりの目印の後ろで捨てた文字数を返す。

    Qwen3-ASR（transcribe.cpp）は長い区間で、終わりの目印の後ろに無関係な英文を書くことがある。目印だけを消すと
    その文が議事録に残るので、最初の終わりの目印から後ろを捨てる。捨てた中身は記録に残さない（録音の内容）。
    目印（空白だけを挟んで続く目印の並び）の前後に空白があれば、取り除いた跡には前の空白（無ければ後ろの空白）
    だけを残し、空白が続かないようにする。改行は保ち、目印を取り除いていない箇所は変えない。
    """
    names: list[str] = []
    dropped = 0
    end = text.find(END_OF_TEXT)
    if end >= 0:
        names.append(END_OF_TEXT[2:-2])
        dropped = len(text) - end - len(END_OF_TEXT)
        text = text[:end]
    names += [token[2:-2] for token in SPECIAL_TOKEN_RE.findall(text)]
    return _SPECIAL_TOKEN_RUN_RE.sub(lambda m: m.group(1) or m.group(2), text), names, dropped


# 保存済み音声 1 本の転写に許す上限。1 時間超の録音でも打ち切らない程度に取りつつ、
# 無限待ちで post-meeting を固めることはしない。ファイル転写の各経路
# （whisper-cli / doggies-speech / transcribe.cpp）で同じ上限を使う。
FILE_TRANSCRIBE_TIMEOUT_SEC = 3600


def file_threads() -> int:
    """会議後の文字起こしに渡すスレッド数（#2987）。論理プロセッサ数が取れなければ 2。

    子プロセスの whisper-cli も、処理の中に読み込む transcribe.cpp（#3170）もこの決まりに従う。
    """
    count = os.cpu_count()
    return 2 if count is None else max(1, count - 2)


#: モデルのファイルが欠けているときの取得方法の案内（既定の取得で入るモデル向け）。
STT_MODELS_RECOVERY = "→ doggies deps ensure --stt-models を実行してダウンロードしてください。"


def require_model(model_path: Path, model: Model, *, language: str, model_key: str, recovery: str) -> None:
    """モデルのファイルがそろっているかを、使う前に確かめる (#799, #898, #901, #1755)。

    欠落していれば source-neutral な :class:`AudioSourceUnavailable` を、ユーザー向けの
    実行可能メッセージ（原因＋取得導線）付きで送出する。取得導線の文（``recovery``）は実行基盤ごとに
    呼び出し側が渡す（whisper.cpp は設定の書き方を案内することがある）。domain（session）は
    ``message`` を不透明に運ぶ。

    判定は :func:`~doggies.models.transcription.model_state` に委ねる（欠落だけでなく、DL が
    途中で切れた不完全ファイルも弾く。#1755）。不完全なら「未ダウンロード」ではなく壊れて
    いる旨を書く: 対処（取り直し）は同じでも、ユーザーが目にするのは「在るのに動かない」
    状態なので、文言が合っていないと自分のファイルが疑わしいと気付けない。
    """
    state = model_state(model, model_path)
    if state is ModelState.READY:
        return
    context = f"  解決言語: {language}\n  モデルキー: {model_key}\n  状態: {state}"
    if state is ModelState.MISSING:
        raise AudioSourceUnavailable(
            f"音声認識モデルが未ダウンロードです: {model.name}\n{context}\n  期待パス: {model_path}\n{recovery}"
        )
    raise AudioSourceUnavailable(
        f"音声認識モデルのファイルが壊れています（ダウンロードが途中で切れています）: {model.name}\n"
        f"{context}\n"
        f"  パス: {model_path}\n"
        f"  期待サイズ: {model.size:,} バイト / 実際: {model_path.stat().st_size:,} バイト\n"
        f"{recovery}（手動での削除は不要です）。"
    )
