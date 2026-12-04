#!/usr/bin/env python3
"""``tests/`` の pyright エラーをファイル単位のベースラインと突き合わせる（#1666）。

``pyright src/doggies`` は CI の必須ゲート（0 errors）だが、``tests/`` は #636 の
typecheck job 導入時から一度もスコープに入ったことがなく、267 件の型エラーが CI の
視野外に溜まっていた（#1666。``git blame`` で確認した限り、#636 は「見ないと決めた」
のではなく単に対象外だった＝未着手）。「全部直す」には fake/stub の型設計判断が要り
費用が見合わない一方、「見ない」を続けると新規に増えても誰も気づけない。

本スクリプトは ``KNOWN_GAPS``（#1543, ``tests/services/confinement/canary.py``）と
同型の「既知の穴を明文化して固定する」方式を採る:

- ``tests/pyright_baseline.json`` に載っているファイルは、記録された件数と**完全一致**を
  要求する（増えても減っても失敗する）。増加は新たな型崩れ、減少は「直したのにベース
  ラインが古いまま」を意味し、どちらも黙って見逃さない（#1666 AC-4 / AC-5）。
- baseline に載っていないファイルはエラー 0 件を要求する。**新規ファイルは自動的に
  こちら側に属する**ので、他 PR が ``tests/`` に新しいファイルを足しても、そのファイル
  自身が型崩れを持ち込まない限りこのチェックは壊れない（合計件数を固定する方式だと、
  無関係な新規ファイルの追加だけでベースラインの意味が変わってしまうため採らなかった）。
- 既存ファイルを直した場合は ``--update`` でベースラインを再生成する。ある行が消えた
  （＝そのファイルが 0 errors になった）ことが、そのまま「直した」ことの記録になる。

exit code: 0 = ベースライン一致 / 1 = drift 検出（増加・減少・新規ファイルいずれも）。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO_ROOT / "tests" / "pyright_baseline.json"
TARGET = "tests"


def run_pyright() -> dict:
    proc = subprocess.run(
        ["pyright", TARGET, "--outputjson"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    # pyright はエラーを見つけると exit code 1 を返す（想定内。0 errors でも json は出る）。
    if not proc.stdout.strip():
        print(proc.stderr, file=sys.stderr)
        raise SystemExit(f"pyright の出力が空でした（exit={proc.returncode}）")
    return json.loads(proc.stdout)


def count_errors_by_file(report: dict) -> Counter:
    return Counter(
        Path(diag["file"]).resolve().relative_to(REPO_ROOT).as_posix()
        for diag in report.get("generalDiagnostics", [])
        if diag.get("severity") == "error"
    )


def load_baseline() -> dict[str, int]:
    if not BASELINE_PATH.exists():
        return {}
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def diff_baseline(baseline: dict[str, int], actual: dict[str, int]) -> list[str]:
    """``baseline`` と ``actual``（ファイル → エラー件数）の差分を人が読める行のリストで返す。

    空リストなら drift なし。pyright を実際に呼ばずに単体テストできるよう ``main`` から
    切り出してある（NEW/UP/DOWN の判定ロジックそのものがこのスクリプトの本体であり、
    ここだけは実行結果を目で確認するだけでなく pytest で固定しておく価値がある）。
    """
    problems: list[str] = []
    for path in sorted(baseline.keys() | actual.keys()):
        expected = baseline.get(path, 0)
        got = actual.get(path, 0)
        if got == expected:
            continue
        if path not in baseline:
            problems.append(f"  NEW  {path}: {got} errors（ベースライン未登録。新規ファイルは 0 件が必須）")
        elif got > expected:
            problems.append(f"  UP   {path}: {expected} -> {got}（新たな型崩れ。修正するか --update で追認する）")
        else:
            problems.append(f"  DOWN {path}: {expected} -> {got}（直っている。--update でベースラインを更新すること）")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--update", action="store_true", help="現状のエラー分布で tests/pyright_baseline.json を再生成する"
    )
    args = parser.parse_args()

    report = run_pyright()
    actual = count_errors_by_file(report)
    total = sum(actual.values())

    if args.update:
        payload = dict(sorted(actual.items()))
        BASELINE_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"ベースラインを更新しました: {len(payload)} files, {total} errors -> {BASELINE_PATH}")
        return 0

    baseline = load_baseline()
    problems = diff_baseline(baseline, actual)

    if problems:
        print(f"tests/ pyright baseline drift（{BASELINE_PATH.relative_to(REPO_ROOT)}）:", file=sys.stderr)
        for line in problems:
            print(line, file=sys.stderr)
        print(
            f"\n合計 {total} errors / {len(actual)} files"
            f"（ベースラインは {sum(baseline.values())} errors / {len(baseline)} files）",
            file=sys.stderr,
        )
        return 1

    print(f"tests/ pyright baseline: {total} errors across {len(actual)} files（ベースラインと一致）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
