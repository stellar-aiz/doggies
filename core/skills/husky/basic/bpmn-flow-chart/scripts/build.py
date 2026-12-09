#!/usr/bin/env python3
"""業務構造ブックから業務フローの HTML を作る。

    読む → 形の検査 → 配置 → 描画の検査 → 書き出し

  読む        <dir>/業務構造.xlsx を読み取り専用で開く
  形の検査    シート・列・選択肢・ID の実在（lib/validate.py）
  配置        図形の位置と線の経路を決める（lib/layout.py）
  描画の検査  線の端が図形に乗っているか、箱が重ならないか、線が他の箱を通らないか（lib/drawcheck.py）
  書き出し    <dir>/業務フロー.html（生成物。改行は LF、読み取り専用。同じフォルダの前の HTML は置き換える）

検査の違反には、止めるものと警告にとどめるものがある（どれがどちらかは validate・drawcheck の docstring）。
止める違反があれば HTML を書かず、前の HTML もそのまま残す。
警告だけなら HTML を書き、標準出力の「警告：」の行と、ページの先頭の一覧に残す。
終了コード: 0 書いた（警告があっても）/ 1 ブックの検査で止めた / 2 ブックを開けない / 3 描画の検査で止めた

使い方:
    doggies tool exec --python build.py --dir <3_Work/…_業務構造/v{n}/outputs>

作業フォルダと版は ``doggies work start`` が決め、``--dir`` にはその版の ``outputs/`` を渡す（#76）。
"""

import argparse
import os
import stat
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# lib/ の隣に __pycache__ を作らせない。スキルのツリーはそのまま install 先へ複製される。
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE / "lib"))

import book  # noqa: E402
import drawcheck  # noqa: E402
import layout  # noqa: E402
import render  # noqa: E402
import schema  # noqa: E402
import validate  # noqa: E402

DESIGN = HERE.parent / "assets" / "design"


def _stop(code: int, title: str, lines: list[str]) -> int:
    print(f"停止：{title}（{len(lines)} 件）。HTML は書いていません。前の HTML があればそのまま残っています。")
    for ln in lines:
        print(f"  - {ln}")
    return code


def write(text: str, path: Path) -> None:
    """一時ファイルに書いてから置き換え、読み取り専用にする。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    if path.exists():
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    os.replace(tmp, path)
    os.chmod(path, stat.S_IREAD)


def build(folder: Path) -> int:
    src = folder / schema.BOOK_NAME
    out = folder / schema.OUT_NAME
    print(f"入力：{src}")
    try:
        sheets = book.read_sheets(src)
    except Exception as e:  # noqa: BLE001  開けない理由は種類ごとに名前を残す
        return _stop(2, "ブックを開けません", [f"{type(e).__name__}: {e}"])
    print("シート：" + "、".join(f"{n}（{len(s['rows'])} 行）" for n, s in sheets.items()))

    errors, form_warnings = validate.check_form(sheets)
    for w in form_warnings:
        print(f"警告：{w}")
    if errors:
        return _stop(1, "ブックの形の検査", errors)
    print(f"形の検査：通過（警告 {len(form_warnings)} 件）")

    model = book.to_model(sheets)
    diagrams = [layout.layout_l1(model)]
    for lid, l2 in model["l2s"].items():
        if l2["nodes"]:
            diagrams.append(layout.layout_l2(l2))
            print(f"  {lid} {l2['name']}：ノード {len(l2['nodes'])}、線 {len(l2['flows'])}")
        else:
            print(f"  {lid} {l2['name']}：図なし（確度 {l2['conf']}）")

    errors, warnings = [], []
    for d in diagrams:
        e, w = drawcheck.check(d)
        errors += e
        warnings += w
    for w in warnings:
        print(f"警告：{w}")
    if errors:
        return _stop(3, "描画の検査（配置の不具合）", errors)
    print(f"描画の検査：通過（図 {len(diagrams)} 枚、警告 {len(warnings)} 件）")

    marked = [{i for i, _ in drawcheck.crossings(d)} for d in diagrams]
    l1 = render.l1_svg(model, diagrams[0], marked[0])
    l2s = {d.name: render.l2_svg(model["l2s"][d.name], d, m) for d, m in zip(diagrams[1:], marked[1:])}
    write(render.page(model, l1, l2s, DESIGN, form_warnings + warnings), out)
    if form_warnings or warnings:
        print(f"警告 {len(form_warnings) + len(warnings)} 件のまま書き出しました。ページの先頭にも一覧を出しています。")
    print(f"出力：{out}")
    return 0


def main(argv=None) -> int:
    # 端末の文字コードで書けない字（ブックの中の絵文字など）でログの途中で落ちないようにする
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--dir", required=True, type=Path, help="業務構造.xlsx のあるフォルダ（work start が返した版の outputs）"
    )
    return build(ap.parse_args(argv).dir)


if __name__ == "__main__":
    sys.exit(main())
