#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成果物のバージョンフォルダ `v{n}/` を用意する。

作業フォルダに `v{数字}` が無ければ雛形から `v1` を作り、あれば
**数値として最大**の版の `src/` を複製して `v{n+1}` を作る（`v9` の次は `v10`）。

日をまたいだ続きで新しい作業フォルダを作るときは `--from` に前の作業フォルダを渡す。
前の作業フォルダの最大の版の `src/` を複製して `v1` を作る（#3307）。前の作業フォルダは
読むだけで書き換えない。指定の確認は作業フォルダを作る前に済ませ、止まったときは何も残さない。

置くのは `src/` だけである。レンダラはスキルが持つので、成果物フォルダに
実装は 1 行も入らない（顧客共有フォルダにコードを置かないため）。

使い方:
    doggies tool exec --python init_flow.py --work-dir <3_Work/YYYYMMDD_HHMM_現状業務フロー> [--from <前の作業フォルダ>]
"""

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKELETON = HERE.parent / "assets" / "skeleton" / "src"

VERSION = re.compile(r"^v(\d+)$")


def versions(work_dir):
    """`v{数字}` のフォルダを (番号, パス) で返す。番号順。"""
    found = []
    for p in work_dir.iterdir():
        if not p.is_dir():
            continue
        m = VERSION.match(p.name)
        if m:
            found.append((int(m.group(1)), p))
    return sorted(found)


def previous_work_src(from_dir, work_dir):
    """`--from` を確かめ、複製元にする最大の版の `src/` を返す。何も作らない。"""
    if not from_dir.is_dir():
        raise SystemExit(f"--from の前の作業フォルダが無い: {from_dir}")
    if work_dir.exists() and os.path.samefile(work_dir, from_dir):
        raise SystemExit(f"--from が --work-dir と同じフォルダを指している: {from_dir}")
    found = versions(from_dir)
    if not found:
        raise SystemExit(f"--from に版（v{{数字}}）が無いので複製できない: {from_dir}")
    if work_dir.exists():
        existing = [p.name for _, p in versions(work_dir)]
        if existing:
            raise SystemExit(
                f"--work-dir には版が既にある（{', '.join(existing)}）。"
                f"--from は新しい作業フォルダの v1 を作るときだけ使う: {work_dir}")
    prev = found[-1][1]
    src_prev = prev / "src"
    if not src_prev.is_dir():
        raise SystemExit(
            f"{from_dir.name}/{prev.name}/src が無いので複製できない。"
            f"最新版の正本が失われている（{src_prev}）")
    return src_prev


def main():
    ap = argparse.ArgumentParser(description="v{n}/ を用意する")
    ap.add_argument("--work-dir", required=True,
                    help="作業フォルダ（3_Work/YYYYMMDD_HHMM_現状業務フロー）")
    ap.add_argument("--from", dest="from_dir",
                    help="前の作業フォルダ。日をまたいだ続きで新しい作業フォルダの v1 を作るときに渡す"
                         "（最大の版の src/ を複製する）")
    a = ap.parse_args()

    work_dir = Path(a.work_dir)
    if work_dir.exists() and not work_dir.is_dir():
        raise SystemExit(f"作業フォルダの位置にファイルがある: {work_dir}")

    from_dir = Path(a.from_dir) if a.from_dir is not None else None
    if from_dir is not None:
        src_prev = previous_work_src(from_dir, work_dir)  # 確かめてから作業フォルダを作る
    work_dir.mkdir(parents=True, exist_ok=True)

    found = versions(work_dir)
    if from_dir is not None:
        out = work_dir / "v1"
        origin = f"前の作業 {from_dir.name}/{src_prev.parent.name}/src の複製。前の作業フォルダは読むだけ"
    elif found:
        n, prev = found[-1]
        src_prev = prev / "src"
        if not src_prev.is_dir():
            raise SystemExit(
                f"{prev.name}/src が無いので複製できない。"
                f"最新版の正本が失われている（{src_prev}）")
        out = work_dir / f"v{n + 1}"
        origin = f"{prev.name}/src の複製"
    else:
        if not SKELETON.is_dir():
            raise SystemExit(f"雛形が見つからない: {SKELETON}")
        src_prev = SKELETON
        out = work_dir / "v1"
        origin = "雛形"

    if out.exists():
        raise SystemExit(f"すでにある: {out}")

    out.mkdir()
    shutil.copytree(src_prev, out / "src")
    # 複製元が読み取り専用だった場合でも編集できるようにする
    for p in (out / "src").rglob("*"):
        if p.is_file():
            p.chmod(p.stat().st_mode | 0o200)

    print(f"{out}  （{origin}）")
    print(f"  編集するのは {out.name}/src/ の中だけ。ビルドは:")
    print(f"  doggies tool exec --python {HERE / 'build.py'} --src {out / 'src'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
