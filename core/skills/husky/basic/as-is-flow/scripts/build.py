#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""現状業務フロー（As-Is・BPMN 2.0）HTML のビルド段。

    load → validate → layout → render → write

  load      <src>/*.toml, <src>/sections/*.md   ← ヒアリングの反映はここだけ
  validate  不変則 18 ＋ データ整合。破れたら出力しないで停止する
  layout    宣言的グラフ → 座標
  render    座標 → SVG、HTML 組み立て、pretty-print
  write     出力 HTML（生成物。誰も編集しない・chmod 444）

意匠は <src> に同名ファイルがあればそれを、無ければ `assets/design/` の既定を使う。
依存は標準ライブラリのみ。

使い方:
    doggies tool exec --python build.py --src <v{n}/src>
    doggies tool exec --python build.py --src <v{n}/src> --out <path.html>
    doggies tool exec --python build.py --src <v{n}/src> --verify <path.html>
"""

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# lib/ の隣に __pycache__ を作らせない。スキルのツリーはそのまま install 先へ
# 複製されるため、生成物が混ざると install の内容ハッシュが揺れる。
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE / "lib"))

import paths  # noqa: E402  （他の lib モジュールより先に configure する必要がある）

DESIGN_DIR = HERE.parent / "assets" / "design"
OUT_NAME = "現状業務フロー_BPMN.html"

# 生成物であることを出力の先頭に明記する。
BANNER = ("<!-- 生成物。直接編集しないこと。\n"
          "     正本は src/ にある（data.toml / flows/*.toml / sections/*.md）。\n"
          "     再生成: doggies tool exec --python build.py --src <src>\n"
          "     直接編集してよいのは、色だけを試す場合の下の :root ブロックに限る。\n"
          "     ただし次のビルドで黙って上書きされる。 -->\n")


def preflight():
    """src 配下の TOML を全部ロードして、構文エラーで先に止まる。"""
    import tomllib

    root = paths.src_root()
    bad = []
    for p in sorted(root.rglob("*.toml")):
        try:
            with open(p, "rb") as fp:
                tomllib.load(fp)
        except tomllib.TOMLDecodeError as e:
            bad.append(f"{p.relative_to(root)}: {e}")
    if bad:
        raise SystemExit("TOML の構文エラー（ビルドを中止）:\n  - " + "\n  - ".join(bad))


def document():
    """出力 HTML を 1 本の文字列として組む（整形前）。"""
    import pages
    import render
    import tokens
    import validate
    from data import AREAS, CHAINS, DOC_TITLE

    # ---- validate：破れていれば成果物を出力しない ----------------------
    err = []
    validate.check_hierarchy(err)
    validate.check_fig_map(err)
    validate.check_map(err)
    validate.check_bpmn(err)
    validate.check_meta(err)
    validate.check_layout(err)
    validate.check_text_fit(err)
    validate.check_caption_overlap(err)
    validate.fail(err)

    # ---- render：章の並びと、章のあいだのページ境界だけをここで持つ ------
    # 散文は src/sections/*.md、表と図は lib/pages.py が供給する。
    b = [pages.section("00_header")]

    b.append("<section class='view' id='v-s1'>")
    b.append(pages.section("s1"))

    b.append("</section><section class='view' id='v-s2'>")
    b.append(pages.section("s2"))

    b.append("</section><section class='view' id='v-s3'>")
    b.append(pages.section("s3"))
    # 各 L2 のページ。図を持つ L2 は業務フロー図、持たない L2 は理由ページ
    for _code, _area, procs in AREAS:
        for pr in procs:
            b.append(f"</section><section class='view' id='v-{pr['id']}'>")
            b.append(pages.flow_page(pr["fig"]) if pr.get("fig")
                     else pages.reason_page(pr["id"]))

    b.append("</section><section class='view' id='v-s4'>")
    b.append(pages.section("s4"))
    for fid in CHAINS:
        b.append(f"</section><section class='view' id='v-{fid}'>")
        b.append(pages.chain_page(fid))

    b.append("</section><section class='view' id='v-s5'>")
    b.append(pages.section("s5"))

    b.append("</section><section class='view' id='v-s6'>")
    b.append(pages.section("s6"))
    b.append("</section>")

    navhtml = pages.nav()
    doc = ("<!DOCTYPE html><html lang='ja'><head><meta charset='utf-8'>"
           "<meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<title>{render.esc(DOC_TITLE)}</title>"
           f"<style>{tokens.css()}</style></head><body>"
           f"<div class='shell'>{navhtml}<div class='wrap'>"
           + "".join(b) + "</div></div>"
           f"<script>{tokens.js()}</script></body></html>")

    err = []
    validate.check_doc(doc, navhtml, err)
    validate.fail(err)
    return doc


def write(doc, path):
    """書き出して読み取り専用にする（手編集を構造的に防ぐ）。"""
    if os.path.exists(path):
        os.chmod(path, 0o644)
    with open(path, "w", encoding="utf-8") as fp:
        fp.write(doc)
    os.chmod(path, 0o444)
    return path


def _body(raw):
    """先頭の生成物バナーを落とす。

    バナーは再生成コマンドを案内するだけの注記なので、比較の対象にしない。
    `--verify` が見るのはレイアウトと本文——つまりロジックの変更だけ。
    """
    i = raw.find(b"-->\n")
    return raw[i + 4:] if i >= 0 else raw


def _report_diff(want, got, limit=10):
    """食い違った行を並べる。バイト数だけでは原因が分からないため。"""
    import difflib

    a = want.decode("utf-8", "replace").split("\n")
    b = got.decode("utf-8", "replace").split("\n")
    shown = 0
    for line in difflib.unified_diff(a, b, "期待", "実際", lineterm="", n=0):
        if line.startswith(("---", "+++")):
            continue
        print("    " + line[:160])
        shown += 1
        if shown >= limit:
            print(f"    …（差分はほかにもある。先頭 {limit} 行のみ表示）")
            break


def main():
    ap = argparse.ArgumentParser(description="現状業務フロー HTML のビルド")
    ap.add_argument("--src", required=True,
                    help="正本ディレクトリ（v{n}/src）")
    ap.add_argument("--out",
                    help=f"出力先。既定は <src> の親の {OUT_NAME}")
    ap.add_argument("--verify", metavar="PATH",
                    help="書き出さず、PATH とバイト一致するかだけを判定する")
    ap.add_argument("--raw", action="store_true",
                    help="pretty-print を無効にする（1 行に詰めた出力）")
    a = ap.parse_args()

    paths.configure(src=a.src, design=DESIGN_DIR)

    preflight()
    raw = document()

    if a.raw:
        doc = raw
    else:
        import render
        doc = BANNER + render.pretty(raw)

    if a.verify:
        want = _body(Path(a.verify).read_bytes())
        got = _body(doc.encode("utf-8"))
        same = want == got
        print(f"{'OK' if same else 'NG'}  {a.verify} と本文がバイト一致：{same}")
        if not same:
            print(f"    期待 {len(want)} バイト / 実際 {len(got)} バイト")
            _report_diff(want, got)
            raise SystemExit(1)
        return

    out = Path(a.out) if a.out else paths.src_root().parent / OUT_NAME
    print(write(doc, str(out)))


if __name__ == "__main__":
    main()
