"""``--json`` の wire（JSONL）を console の locale に依存させず UTF-8 で書く共有 seam（#1934）。

**なぜ要るか**: wire を書く経路は「書き先の ``TextIO`` に ``ensure_ascii=False`` の JSON 文字列を
``write`` する」形で各犬に散っている。書き先が素の ``sys.stdout`` のとき、その encoding は OS の
ANSI コードページに従うため、ja-JP Windows（ACP=932）では 2 通りに壊れる（2026-09-01 実測）:

- **プロセスごと死ぬ**: CP932 に無い文字が 1 つでも混じると ``UnicodeEncodeError``。
  ``doberman reframe --json`` は ``·``（U+00B7）1 文字で落ち、desktop の「文脈のメンテ」が
  ja-JP Windows で機能ごと使えなかった
- **文字化けする**: 日本語は CP932 として encode できてしまうため、plugin の犬の ``status --json`` は
  cp932 バイト列を吐く。UTF-8 前提の消費側（desktop の ``LineBuffer``）でパース不能になる
  （#1865 の "invalid utf-8 sequence" と同じ形）

**なぜ書き込みの隘路（choke point）で直すか**: wire の書き込みは犬ごとの
``commands/{dog}/event_handlers.py`` の ``write_jsonl_line`` を必ず 1 回通る。ここで固定すれば
``--json`` の入口を数え上げずに全経路が UTF-8 になり、将来書き込み地点が増えても漏れない。

Issue #1934 の当初案は ``shepherd`` の ``claim_jsonl_stdout()``（fd 1 を dup して UTF-8 で開き、
fd 1 自体は stderr へ付け替える）への一本化だったが、次の 3 点で採らなかった:

1. **confined 再実行を壊す**。``shepherd correct`` / ``doberman reframe`` は入口で自分自身を
   confined 再実行する（``services/confinement``）。その実体は親の fd 1 をそのまま子の stdout に
   渡す（``child_stderr.run_with_stderr_tee``）ので、host 側で claim すると**子の fd 1 が stderr になり
   wire が丸ごと消える**。claim できるのは confined 子の中だけになる
2. **その「子の中」は既存ユニットテストが駆動している位置**であり、``claim_jsonl_stdout`` は
   fd レベルかつ不可逆なので ``contextlib.redirect_stdout`` / ``CliRunner`` の捕捉が効かなくなる
   （前例: ``tests/commands/test_shepherd_recordings.py`` の注記）
3. **#1763 を無効化する**。claim 後は ``commands/wire_errors.emit_wire_error``（``sys.stdout``
   へ書く）が stderr に落ち、host 側失敗を desktop へ届ける seam が無言で死ぬ

``claim_jsonl_stdout`` 自体は listen / recordings で実戦済みなので**そのまま残す**。その stream は
``encoding="utf-8"`` なので下の fast path を通り、挙動はバイト単位で不変である。
"""

from __future__ import annotations

import codecs
from typing import TextIO


def _writes_utf8(out: TextIO) -> bool:
    """``out`` へのテキスト書き込みがそのまま UTF-8 バイトになるか。

    ``encoding`` を持たない stream（``StringIO`` 等のテスト二重）は encode を挟まないので
    「UTF-8 側」として扱う。未知の encoding 名は安全側（＝バイト経路）へ倒す。
    """
    encoding = getattr(out, "encoding", None)
    if not encoding:
        return True
    try:
        return codecs.lookup(encoding).name == "utf-8"
    except LookupError:
        return False


def write_utf8_line(out: TextIO, line: str) -> None:
    """``line`` を 1 行（末尾 LF）として ``out`` へ UTF-8 で書き、即 flush する。

    ``out`` が UTF-8 でない encoding を持ち、かつ生バイト層（``buffer``）を提供する場合だけ、
    テキスト層を flush してからバイト層へ UTF-8 を直接書く。それ以外（UTF-8 の書き先／バイト層を
    持たない stream）は従来どおりテキスト層へ書く。

    flush は「パイプ越しの逐次読取」のための既存契約なので、どの経路でも必ず行う。バイト層へ
    書く前のテキスト層 flush は、未 flush の先行出力を追い越して行が入れ替わるのを防ぐ。
    """
    payload = line + "\n"
    # テキスト層に任せると UTF-8 にならない場合だけバイト層を掴む（掴めなければ従来経路）。
    buffer = None if _writes_utf8(out) else getattr(out, "buffer", None)
    if buffer is None:
        out.write(payload)
        out.flush()
        return
    out.flush()
    buffer.write(payload.encode("utf-8"))
    buffer.flush()
