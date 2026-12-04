"""PyInstaller 用エントリポイント（#947）。

``pyproject.toml`` の `[project.scripts]` は `doggies.cli:cli` という
module:attr 参照だが、PyInstaller の `Analysis` は実行可能な `.py` スクリプトを
要求するため、それを呼ぶだけの薄いラッパーをここに置く。
"""

import sys

#: stdout / stderr が渡っていなかったときに stderr へ残す行の頭。doctor が
#: ``confined-stderr.log`` からこの語で拾う（``core/dogs/shepherd/doctor.md``）。
STDIO_MISSING_MARK = "[doggies] stdio_missing:"


def _harden_frozen_stdio() -> None:
    """frozen 実行の stdout / stderr を UTF-8 化する。stream が無くても落ちない（#2348）。

    doggies の CLI ヘルプ文言・出力は日本語を含む。Windows の frozen 実行では
    stdout/stderr が既定でコンソールのレガシーコードページ（例: cp1252）に
    紐づき、日本語文字で UnicodeEncodeError になる（CI の Windows ビルドで
    実機確認）。frozen 実行の唯一の入口であるここで明示的に UTF-8 化する。

    Windows の Python は起動時に標準ハンドルが無効だと ``sys.stdout`` / ``sys.stderr`` を
    ``None`` にする。desktop の ``--json`` host から起こした confined 子がこれを踏み、
    doggies のコードに入る前にここで ``AttributeError`` で死んでいた（#2348）。
    ``commands/console_encoding.harden_console_streams`` と同じく、``reconfigure`` を
    持たない stream は飛ばし、失敗しても握る — ここは保険であって、ここで落ちては本末転倒。

    無効だった stream の名前は、生きている stderr へ 1 行残す（値ではなく事実。doctor が
    ``confined-stderr.log`` から「子に stdio が渡っていなかった」を読めるように）。
    """
    missing = [name for name in ("stdout", "stderr") if getattr(sys, name) is None]
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001, S110  保険の seam で落ちない（docstring）
            pass
    if missing and sys.stderr is not None:
        try:
            sys.stderr.write(f"{STDIO_MISSING_MARK} {','.join(missing)}\n")
            sys.stderr.flush()
        except Exception:  # noqa: BLE001, S110  観測の 1 行で起動を止めない
            pass


if getattr(sys, "frozen", False):
    _harden_frozen_stdio()

from doggies.cli import cli  # noqa: E402  frozen 分岐の後に import する

if __name__ == "__main__":
    cli()
