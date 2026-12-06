"""人間向け console（Rich / ``print``）を cp932 端末で殺さないための入口 seam（#1996）。

**なぜ要るか**: ja-JP Windows（ACP=932）では ``sys.stdout`` / ``sys.stderr`` の encoding が
cp932 になる。装飾グリフ（``▶`` U+25B6 / ``⚠`` / ``✗`` 等）は cp932 に無いので、1 文字でも
書いた瞬間 ``UnicodeEncodeError`` が上がり **プロセスごと落ちる**（#1996 の mode a。実機では
``shepherd`` の「終了」後に ``'cp932' codec can't encode character '▶'`` で議事録化が丸ごと
死んだ）。装飾グリフは ``src/doggies`` の出力行だけで 20 ファイル・全犬に散っており、置換で
数え上げるのは現実的でない（#1996 意思決定）。そこで**入口 1 箇所で構造的に消す**。

**なぜ encoding も UTF-8 へ統一するか（#2026 で訂正）**: #1996 の初版は ``errors`` だけを変え、
「cp932 の対話端末に UTF-8 を書くと日本語が化ける」として encoding を native のまま残した。
**これは Python 3.6+ の Windows console 実装を反映していない誤った推論だった**（2026-09-11、
ja-JP / ACP=932 実機で実測）:

===================================  =========================  ============  ======================
経路                                 ``sys.stdout.encoding``    ``isatty()``  ``buffer.raw`` の型
===================================  =========================  ============  ======================
実コンソール（cmd.exe）              **utf-8**                  True          ``_WindowsConsoleIO``
パイプ / リダイレクト                **cp932**                  False         ``FileIO``
===================================  =========================  ============  ======================

実コンソールでは Python が ``WriteConsoleW``（ワイド文字 API）でコードページを迂回するため、
``stdout.encoding`` は**最初から utf-8**（``locale.getpreferredencoding()`` は cp932 でも）。
cp932 になるのは**パイプ / リダイレクト時だけ**で、そこでの消費者は端末ではなく機械
（desktop / CI / 別プロセス）である。したがって無条件 UTF-8 化は、対話端末では実質 no-op、
パイプでは**まさに必要な修正**になる。``isatty()`` で分岐しても結果が変わらないので分岐しない。

encoding を native のままにしていたことが #2026 の直接原因だった: desktop は
``tauri-plugin-shell``（Rust）が **stdout と stderr の両方を strict UTF-8 で decode** するため、
cp932 バイトが 1 つでも出ると ``invalid utf-8 sequence`` で操作ごと失敗する。``shepherd lead``
（``--json`` を持たず ``Console()`` → stdout へ直書き）と ``regenerate-minutes``（``claim_jsonl_stdout``
が fd を付け替えた先の実 stderr）の両方が、この 1 つの穴を別の形で踏んでいた。

**wire（``--json``）とは無関係**: 機械可読な JSONL は ``commands/jsonl_wire.write_utf8_line``
がバイト層へ UTF-8 を直接書いて守る（#1934）。あちらは ``encoding`` を見て経路を選ぶので、
ここで UTF-8 に統一すると「テキスト層がそのまま UTF-8」の fast path を通るだけで、出るバイトは
変わらない。**人間向け＝ここ、機械向け＝jsonl_wire** と役割を分ける。

frozen 配布ビルドは ``scripts/_doggies_entrypoint.py`` が先に UTF-8 化するが、そちらの
``reconfigure(encoding=...)`` は ``errors`` を ``strict`` に戻すため、ここの適用は無駄にならない
（``errors="replace"`` を上書きし直す）。

**マーカー定数（#2009）**: seam が守るのは *encode* までで、**表示**は守れない。ja-JP の
cmd.exe / PowerShell はコンソールのコードページとフォントが cp932 相当なので、UTF-8 で正しく
書いた ``⚠ ✗ ⏭ ⛔`` も豆腐・空白に落ちて進捗と状態の意味が読み取れない（#2026 の UTF-8 統一で
``?`` への退避は起きなくなったが、読めないことは変わらない）。そこで cp932 で表現できる
マーカー語彙を本 module に 1 本化し、人間向け console の出力箇所がこれを参照する
（``MARK_*`` / ``DASH``。正本タプルは ``CONSOLE_MARKERS``）。

``models/`` ``services/`` ``tui/`` の出力箇所は**同じ綴りのリテラルを直書き**する。依存方向
（``commands/`` → ``domain/`` → ``services/``・``models/``。AGENTS.md）を保つため下位層から
本 module を import しない。語彙の drift は ``tests/commands/test_console_encoding.py`` の
AST sweep（出力コール内リテラルの cp932 encode 可能性）が防ぐ。
"""

from __future__ import annotations

import sys
from contextlib import suppress
from typing import Any, TextIO

#
# cp932-safe な console マーカー語彙（#2009）
#
# **括弧の中身を小文字・``#``・``/``・``@`` で始めてはならない。** Rich のマークアップ正規表現
# （``rich.markup.RE_TAGS`` = ``\[([a-z#/@][^[]*?)]``）がそれをタグとして食うため、
# ``console.print("[dim][skip] x[/]")`` は ``[skip]`` を**黙って消して** ``" x"`` だけを出す
# （例外も出ないので気づけない。#2009 で実測）。Issue の例示にあった ``[skip]`` を採らず
# 全て大文字にしているのはこの理由である。
#
# 置換元のグリフを各定数に併記するのは、cp932 端末の報告（「? が出る」）から**どの語彙が
# 退避されたか**を逆引きできるようにするため（観測性の原則）。
#
MARK_OK = "[OK]"
"""成功・完了。旧 ``✓``（U+2713）/ ``✅``（U+2705）。"""

MARK_NG = "[NG]"
"""失敗・不可。旧 ``✗``（U+2717）/ ``✖``（U+2716）。"""

MARK_WARN = "[!]"
"""警告。旧 ``⚠``（U+26A0。VS16 ``U+FE0F`` 付きの ``⚠️`` も含む）。"""

MARK_SKIP = "[SKIP]"
"""工程のスキップ。旧 ``⏭``（U+23ED）。"""

MARK_STOP = "[STOP]"
"""クリーン中断（上限検知等）。旧 ``⛔``（U+26D4）。"""

MARK_TIME = "[TIME]"
"""タイムアウト。旧 ``⏱``（U+23F1）。"""

MARK_RETRY = "[RETRY]"
"""リトライ。旧 ``↻``（U+21BB）。"""

MARK_PARTIAL = "[~]"
"""部分完了。旧 ``◐``（U+25D0）。"""

MARK_TODO = "-"
"""未着手。旧 ``·``（U+00B7）を**状態マーカーとして**使っていた箇所。"""

MARK_CHAT = "[CHAT]"
"""チャット行。旧 ``💬``（U+1F4AC）。"""

MARK_PAUSE = "[PAUSE]"
"""沈黙・待機。旧 ``⏸``（U+23F8）。"""

MARK_TOOL = "[TOOL]"
"""ツール実行。旧 ``⚙``（U+2699）。"""

DASH = "―"
"""区切りのダッシュ。旧 ``—``（U+2014）→ ``―``（U+2015 = cp932 0x815C）。

字形は同じなので **UTF-8 端末の見た目を変えないまま** cp932 でも書ける。ASCII ``-`` へ
落とさないのはこのため（#2009 AC-3）。
"""

CONSOLE_MARKERS: tuple[str, ...] = (
    MARK_OK,
    MARK_NG,
    MARK_WARN,
    MARK_SKIP,
    MARK_STOP,
    MARK_TIME,
    MARK_RETRY,
    MARK_PARTIAL,
    MARK_TODO,
    MARK_CHAT,
    MARK_PAUSE,
    MARK_TOOL,
    DASH,
)
"""語彙の正本。テストがこれを数え上げて cp932 encode 可能性と Rich 安全性を検査する。

**語彙を足したらここにも足す**（足さないとテストが新しい定数を見ないので、``[skip]`` 型の
事故が再発しても気づけない）。
"""

#: 判定に使う「cp932 に無い」グリフ。実機で落ちた文字そのもの（U+25B6）を使う。
#: 出力に混ぜると診断が診断対象の壊れ方を踏むので、報告には codepoint 名の方を載せる。
_PROBE_GLYPH = "▶"
_PROBE_GLYPH_NAME = "U+25B6"


def harden_console_streams() -> None:
    """``sys.stdout`` / ``sys.stderr`` を UTF-8 に統一し、変換不能文字を退避に落とす（CLI 入口で 1 回）。

    ``encoding="utf-8"`` と ``errors="replace"`` を**無条件に**設定する。無条件でよい理由は
    module docstring の実測表を参照（実コンソールは元々 utf-8 なので no-op、cp932 になるのは
    機械消費者へ渡るパイプ / リダイレクトだけ）。``reconfigure`` を持たない stream（pytest の
    ``StringIO``、``redirect_stdout`` の差し替え先）は素通りする。reconfigure が失敗しても
    握り潰す — この seam は保険であって、ここで落ちては本末転倒である。

    ``--json`` の wire を確保する ``claim_jsonl_stdout()``（fd を dup して付け替える）より前に
    走るが、こちらは fd を触らずテキスト層だけを変えるので順序契約を壊さない。claim 後は
    Rich / print が stderr 側の fd へ流れるため、**stdout だけでなく stderr にも必ず適用する**
    （desktop から ``--json`` で spawn された子は、この stderr の decode で失敗していた。#2026）。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        with suppress(Exception):
            reconfigure(encoding="utf-8", errors="replace")


def pin_utf8_streams(*streams: TextIO | None) -> None:
    """渡された stream を UTF-8 に固定する（標準入力を文字として読む道具・経路が読む前に呼ぶ）。

    **なぜ要るか**: ja-JP Windows では、パイプの ``sys.stdin`` の既定 encoding が cp932 になる。
    Codex / desktop は UTF-8 で送るので、そのまま読むと日本語が別の文字列に化ける
    （MCP の ``tools_list_timeout``、議事録修正の置換元の不一致、``--value-stdin`` の化け、#22）。
    ``errors`` は触らない（入力は壊れたバイトを黙って置換せず、``invalid_encoding`` 等で拒否できる
    ようにしておく）。``reconfigure`` を持たない stream（テストの ``StringIO`` 等）は素通りする。
    """
    for stream in streams:
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8")


def stream_encoding_state(stream: TextIO | None) -> dict[str, Any]:
    """``stream`` に cp932 外グリフを書いたら何が起きるかを**実際に encode して**返す。

    ``doctor env`` の console 判定はここだけを呼ぶ（判定を二重実装すると「doctor は OK と
    言うのに犬は落ちる」という最悪の観測性になる — ``doctor_env`` module docstring の原則）。

    ``verdict`` の語彙（human 表 / ``--json`` / RunLog ``env_snapshot`` で同一）:

    - ``ok``: そのまま書ける（UTF-8 = seam 適用済み、または encoding を持たない stream）
    - ``degraded``: 書けるが別の文字へ退避される（cp932 + ``errors=replace``）
    - ``crash_risk``: ``UnicodeEncodeError`` で **プロセスが落ちる**（素の cp932）

    ここは **crash 安全性しか見ない**。「落ちないが desktop が decode できない」（#2026 の
    実機症状）は別軸なので、``doctor_env._probe_console_encoding`` の ``desktop_transport``
    が担当する。1 つの verdict に混ぜると、cp932 + ``replace`` が ``degraded`` = 許容と
    読まれて見逃される。
    """
    encoding = getattr(stream, "encoding", None)
    errors = getattr(stream, "errors", None)
    state: dict[str, Any] = {"encoding": encoding, "errors": errors, "probe": _PROBE_GLYPH_NAME}
    if not encoding:
        # encoding を持たない stream は encode を挟まない（テスト二重・in-memory リダイレクト）。
        state["verdict"] = "ok"
        return state
    try:
        raw = _PROBE_GLYPH.encode(encoding, errors or "strict")
    except (UnicodeEncodeError, LookupError) as exc:
        state["verdict"] = "crash_risk"
        state["error"] = str(exc)
        return state
    state["verdict"] = "ok" if raw.decode(encoding, "replace") == _PROBE_GLYPH else "degraded"
    return state
