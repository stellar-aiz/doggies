#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""調査のバージョンフォルダ `v{n}/` を雛形から用意する（#2630）。

作業フォルダに `v{数字}` が無ければ `v1` を作り、計画ファイル・台帳・報告書の雛形を置く。
あれば **数値として最大** の版の計画と `outputs/` を複製して `v{n+1}` を作る（`v9` の次は
`v10`）。Light → Deep の引き上げはこの複製の上で行うので、既存の ID はそのまま引き継がれる。
判定結果（check-result*.json）は複製しない。

日をまたいだ続きで新しい作業フォルダを作るときは `--from` に前の作業フォルダを渡す。
前の作業フォルダの最大の版から同じものを複製して `v1` を作る（#3307）。前の作業フォルダは
読むだけで書き換えない。指定の確認は作業フォルダを作る前に済ませ、止まったときは何も残さない。

書式（列・項目・見出し・語彙）は `spec.py` が正本で、ここはそれを書き出すだけ。

使い方:
    doggies tool exec --python init.py --work-dir <3_Work/YYYYMMDD_HHMM_調査名> [--from <前の作業フォルダ>]
"""

import argparse
import csv
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True  # スキルのツリーに生成物を混ぜない（install の内容ハッシュが揺れる）
sys.path.insert(0, str(HERE))

import spec  # noqa: E402

VERSION = re.compile(r"^v(\d+)$")


def versions(work_dir):
    """`v{数字}` のフォルダを (番号, パス) で返す。番号順。"""
    found = []
    for p in work_dir.iterdir():
        m = VERSION.match(p.name)
        if p.is_dir() and m:
            found.append((int(m.group(1)), p))
    return sorted(found)


def plan_skeleton():
    """計画ファイルの雛形。項目名・語彙は spec から出す。"""
    comment = "\n".join(f"# {line}" for line in spec.vocabulary_text().splitlines())
    paths = " / ".join(f"{k}={v}" for k, v in spec.SEARCH_PATHS.items())
    return f"""# 調査計画（desk-research）。値は LLM が書き、書式は scripts/spec.py が決める。
{comment}

title = ""
# 計画全体の既定の深さ（{" / ".join(spec.DEPTHS)}）。設問ごとの depth が無いときに使う
depth = "{spec.DEFAULT_DEPTH}"

[[questions]]
id = "Q-001"
text = ""
# 期待する事実（充足判定の基準）。依頼の条件をそのまま入れた事実を 1 つ以上含める
expected_facts = [""]
# 情報源の候補（任意）
candidate_sources = [""]
# この設問の深さ。deep なら {"・".join(spec.PROFILE["deep"]["required_paths"])} の検索語がそれぞれ要る
depth = "{spec.DEFAULT_DEPTH}"

# 検索パスと検索語。path は {paths}
[[questions.searches]]
path = "main"
query = ""
"""


def findings_skeleton():
    return "".join(f"## {h}\n\nなし\n\n" for h in spec.REQUIRED_HEADINGS)


def write_csv_header(path, columns):
    with open(path, "w", encoding="utf-8", newline="") as fp:
        csv.writer(fp).writerow(columns)


def create_v1(out):
    outputs = out / spec.OUTPUTS_DIR
    outputs.mkdir(parents=True)
    (out / spec.PLAN_FILE).write_text(plan_skeleton(), encoding="utf-8")
    write_csv_header(outputs / spec.SOURCES_FILE, spec.SOURCE_COLUMNS)
    write_csv_header(outputs / spec.CLAIMS_FILE, spec.CLAIM_COLUMNS)
    (outputs / spec.FINDINGS_FILE).write_text(findings_skeleton(), encoding="utf-8")


def check_copyable(prev):
    if not (prev / spec.PLAN_FILE).is_file() or not (prev / spec.OUTPUTS_DIR).is_dir():
        raise SystemExit(f"{prev.name} に {spec.PLAN_FILE} か {spec.OUTPUTS_DIR}/ が無いので複製できない: {prev}")


def copy_previous(prev, out):
    check_copyable(prev)
    out.mkdir()
    shutil.copy2(prev / spec.PLAN_FILE, out / spec.PLAN_FILE)
    shutil.copytree(prev / spec.OUTPUTS_DIR, out / spec.OUTPUTS_DIR)


def previous_work_version(from_dir, work_dir):
    """`--from` を確かめ、複製元にする最大の版を返す。何も作らない。"""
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
                f"--from は新しい作業フォルダの v1 を作るときだけ使う: {work_dir}"
            )
    prev = found[-1][1]
    check_copyable(prev)
    return prev


def main():
    ap = argparse.ArgumentParser(description="desk-research の v{n}/ を用意する")
    ap.add_argument("--work-dir", required=True, help="作業フォルダ（3_Work/YYYYMMDD_HHMM_調査名）")
    ap.add_argument(
        "--from",
        dest="from_dir",
        help="前の作業フォルダ。日をまたいだ続きで新しい作業フォルダの v1 を作るときに渡す（最大の版から複製する）",
    )
    a = ap.parse_args()

    work_dir = Path(a.work_dir)
    if work_dir.exists() and not work_dir.is_dir():
        raise SystemExit(f"作業フォルダの位置にファイルがある: {work_dir}")

    from_dir = Path(a.from_dir) if a.from_dir is not None else None
    if from_dir is not None:
        prev = previous_work_version(from_dir, work_dir)  # 確かめてから作業フォルダを作る
    work_dir.mkdir(parents=True, exist_ok=True)

    found = versions(work_dir)
    if from_dir is not None:
        out = work_dir / "v1"
        copy_previous(prev, out)
        origin = (
            f"前の作業 {from_dir.name}/{prev.name} の計画と {spec.OUTPUTS_DIR}/ の複製"
            "（ID はそのまま引き継ぐ。判定結果は複製しない。前の作業フォルダは読むだけ）"
        )
    elif found:
        n, prev = found[-1]
        out = work_dir / f"v{n + 1}"
        if out.exists():
            raise SystemExit(f"すでにある: {out}")
        copy_previous(prev, out)
        origin = f"{prev.name} の計画と {spec.OUTPUTS_DIR}/ の複製（ID はそのまま引き継ぐ。判定結果は複製しない）"
    else:
        out = work_dir / "v1"
        create_v1(out)
        origin = "雛形"

    print(f"{out}  （{origin}）")
    print(f"  書くのは {out.name}/{spec.PLAN_FILE} と {out.name}/{spec.OUTPUTS_DIR}/ の中だけ。検証は:")
    print(f"  doggies tool exec --python {HERE / 'check.py'} --version-dir {out}")
    print()
    print(spec.vocabulary_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
