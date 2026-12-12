#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""調査の版 `v{n}/` を雛形か前の版から用意する（#2630・#76・#80）。

作業フォルダと版を決めて作るのは `doggies work start` だけで、ここは返った版（`--version-dir`）の
中身を用意するだけ。版を数えない。台帳と報告書の書きかけは `draft/` に置き、`outputs/` には書かない
（`outputs/` へ揃えるのは検査を通したときの `check.py` だけ）。

- 計画ファイルが無く `--from` も無ければ、計画ファイルと `draft/` に台帳・報告書の雛形を置く
- `--from <前の版>` があれば、その版の計画と、台帳・報告書を新しい版の `draft/` に複製する。
  台帳・報告書は、前の版の `outputs/` に納品物があればそこから、無ければ（途中でやめた版）
  `draft/` から写す（同じフォルダの前の版でも、日をまたいだ続きの前の作業フォルダの版でもよい）。
  判定結果（check-result*.json）は複製しない。ID はそのまま引き継がれるので、Light → Deep の
  引き上げはこの複製の上で行う。前の版は読むだけ
- 計画ファイルが既にある版（作業中の続き）は書き換えない。そろっていればその旨を出して終わり、
  台帳か報告書が欠けていれば欠けた名前を出して止まる。`--from` 付きなら上書きせずに止まる

`work start` が作った空の `outputs/` があっても止まらない。止まるときは何も書かない。
書式（列・項目・見出し・語彙）は `spec.py` が正本で、ここはそれを書き出すだけ。

使い方:
    doggies tool exec --python init.py --version-dir <3_Work/YYYYMMDD_HHMM_調査名/v{n}> [--from <前の版>]
"""

import argparse
import csv
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True  # スキルのツリーに生成物を混ぜない（install の内容ハッシュが揺れる）
sys.path.insert(0, str(HERE))

import spec  # noqa: E402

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


def missing_files(version):
    """計画と `draft/` の台帳・報告書のうち、無いもの（版からの相対パス）。"""
    names = [spec.PLAN_FILE, *(f"{spec.DRAFT_DIR}/{name}" for name in spec.DELIVERABLES)]
    return [name for name in names if not (version / name).is_file()]


def in_use(version):
    """`draft/` と `outputs/` に既にある物（版からの相対パス）。雛形や複製で上書きしないために見る。"""
    used = []
    for name in (spec.DRAFT_DIR, spec.OUTPUTS_DIR):
        d = version / name
        if d.is_dir():
            used += [f"{name}/{p.name}" for p in d.iterdir()]
    return sorted(used)


def create_skeleton(version):
    draft = version / spec.DRAFT_DIR
    draft.mkdir(parents=True, exist_ok=True)
    (version / spec.PLAN_FILE).write_text(plan_skeleton(), encoding="utf-8")
    write_csv_header(draft / spec.SOURCES_FILE, spec.SOURCE_COLUMNS)
    write_csv_header(draft / spec.CLAIMS_FILE, spec.CLAIM_COLUMNS)
    (draft / spec.FINDINGS_FILE).write_text(findings_skeleton(), encoding="utf-8")


def ledger_dir(source):
    """前の版で台帳・報告書を写す元。3 つ揃った納品物（`outputs/`）があればそれ、無ければ書きかけ（`draft/`）。"""
    for name in (spec.OUTPUTS_DIR, spec.DRAFT_DIR):
        if all((source / name / f).is_file() for f in spec.DELIVERABLES):
            return source / name
    return None


def check_source(source, version):
    """`--from` の版を確かめ、台帳・報告書を写す元を返す。何も作らない。"""
    if not source.is_dir():
        raise SystemExit(f"--from の前の版が無い: {source}")
    if version.exists() and os.path.samefile(version, source):
        raise SystemExit(f"--from が --version-dir と同じ版を指している: {source}")
    ledgers = ledger_dir(source)
    if not (source / spec.PLAN_FILE).is_file() or ledgers is None:
        raise SystemExit(
            f"--from の版に {spec.PLAN_FILE} か、{spec.OUTPUTS_DIR}/ か {spec.DRAFT_DIR}/ に揃った台帳・報告書が無いので"
            f"複製できない（計画のある版を渡す）: {source}"
        )
    return ledgers


def copy_source(source, ledgers, version):
    version.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / spec.PLAN_FILE, version / spec.PLAN_FILE)
    shutil.copytree(ledgers, version / spec.DRAFT_DIR, dirs_exist_ok=True)


def prepare(version, source):
    """版を用意し、出どころの説明を返す。止まるときは何も書かずに SystemExit。"""
    if version.exists() and not version.is_dir():
        raise SystemExit(f"版の位置にファイルがある: {version}")
    if (version / spec.PLAN_FILE).exists():
        if source is not None:
            raise SystemExit(
                f"{version.name} には {spec.PLAN_FILE} が既にあるので --from で上書きしない。"
                f"作業中の版はそのまま続ける: {version}"
            )
        missing = missing_files(version)
        if missing:
            raise SystemExit(f"作業中の版に必要なファイルが欠けている（{', '.join(missing)}）: {version}")
        return "作業中の版（書き換えていない）"
    used = in_use(version)
    if used:
        raise SystemExit(f"{version.name} に物があるのに {spec.PLAN_FILE} が無い（{', '.join(used)}）。上書きしない: {version}")
    if source is not None:
        ledgers = check_source(source, version)
        copy_source(source, ledgers, version)
        return (
            f"{source.parent.name}/{source.name} の計画と {ledgers.name}/ の台帳・報告書を {spec.DRAFT_DIR}/ へ複製"
            "（ID はそのまま引き継ぐ。判定結果は複製しない。前の版は読むだけ）"
        )
    create_skeleton(version)
    return "雛形"


def main():
    ap = argparse.ArgumentParser(description="desk-research の v{n}/ を用意する")
    ap.add_argument("--version-dir", required=True, help="work start が返した版（3_Work/YYYYMMDD_HHMM_調査名/v{n}）")
    ap.add_argument(
        "--from",
        dest="from_dir",
        help="複製元の前の版（計画のある版。同じフォルダの前の版か、日をまたいだ続きの前の作業フォルダの版）",
    )
    a = ap.parse_args()

    version = Path(a.version_dir)
    source = Path(a.from_dir) if a.from_dir is not None else None
    origin = prepare(version, source)

    print(f"{version}  （{origin}）")
    print(f"  書くのは {version.name}/{spec.PLAN_FILE} と {version.name}/{spec.DRAFT_DIR}/ の中だけ。")
    print(f"  {spec.OUTPUTS_DIR}/ には書かない（検証が通ると check.py が揃える）。検証は:")
    print(f"  doggies tool exec --python {HERE / 'check.py'} --version-dir {version}")
    print()
    print(spec.vocabulary_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
