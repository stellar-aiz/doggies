#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2 つの出力 HTML を突き合わせる。

**意図しない変更が混ざっていないか**を確かめる道具。ヒアリングを反映すると
狙った図は当然変わるが、狙っていない図まで動いていたら、それは
`src/tokens.toml` や `lib/layout.py` に触った副作用である。

    cp 現状業務フロー_BPMN.html before.html    ← 編集前に控えを取る
    （src/ を編集して python3 build.py）
    python3 compare.py before.html 現状業務フロー_BPMN.html

  - 「図 X … 一致」    … その図は 1 バイトも動いていない
  - 「図 X … ★差あり」 … 動いた。狙った図だけがここに出るのが正しい

`--fig <図ID>` を付けると、その図の図形の差だけを詳しく出す。
"""

import argparse
import io
import re


def style_of(html):
    m = re.search(r"<style>(.*?)</style>", html, re.S)
    return m.group(1) if m else ""


def class_rules(css):
    """クラス → {font-size, font-weight}。`var()` は `:root` の値で解決する。"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    vals = dict(re.findall(r"--([\w-]+):([^;\n]+);", css))
    rv = lambda x: re.sub(r"var\(--([\w-]+)\)",
                          lambda m: vals[m.group(1)].strip(), x).strip()
    out = {}
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        d = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+)", body))
        for s in sel.split(","):
            s = s.strip()
            if not s.startswith(".") or " " in s or "." in s[1:]:
                continue
            e = out.setdefault(s[1:], {})
            for k in ("font-size", "font-weight"):
                if k in d:
                    e[k] = rv(d[k])
    return out


def _text_canon(html):
    """`<text>` タグを『実効指定』に正規化する。

    クラス名の付け替えと「属性 → CSS クラス」の移動を吸収したうえで、
    それ以外の 1 バイトの違いも見逃さないための形。
    """
    css = class_rules(style_of(html))
    body = re.sub(r"<style>.*?</style>", "<style/>", html, flags=re.S)

    def rep(m):
        a = dict(re.findall(r"([\w-]+)='([^']*)'", m.group(0)))
        r = css.get(a.get("class", ""), {})
        fs = re.sub(r"px$", "", str(a.get("font-size") or r.get("font-size", "")))
        fw = a.get("font-weight") or r.get("font-weight", "")
        return (f"<text x='{a.get('x')}' y='{a.get('y')}' "
                f"anchor='{a.get('text-anchor')}' base='{a.get('dominant-baseline')}' "
                f"fs='{float(fs):g}' fw='{fw}'>")

    return re.sub(r"<text\b[^>]*>", rep, body), css


def texts(html):
    css = class_rules(style_of(html))
    out = []
    for tag, inner in re.findall(r"(<text\b[^>]*>)(.*?)</text>", html, re.S):
        a = dict(re.findall(r"([\w-]+)='([^']*)'", tag))
        r = css.get(a.get("class", ""), {})
        fs = re.sub(r"px$", "", str(a.get("font-size") or r.get("font-size", "")))
        fw = a.get("font-weight") or r.get("font-weight", "")
        out.append((a.get("x"), a.get("y"), a.get("text-anchor"),
                    a.get("dominant-baseline"),
                    f"{float(fs):g}" if fs else "", str(fw), inner))
    return out


def shapes(html, fid=None):
    """図ごとの図形の要約（座標・寸法・点列）。レイアウト差分の比較用。"""
    out = {}
    for svg in re.findall(r"<svg\b.*?</svg>", html, re.S):
        t = re.search(r"<title>(.*?)</title>", svg, re.S)
        key = re.search(r"url\(#ar-seq-([\w-]+)\)", svg)
        name = key.group(1) if key else (t.group(1) if t else "?")
        if fid and name != fid:
            continue
        items = []
        for m in re.finditer(r"<(rect|circle|polygon|polyline|path|line)\b([^>]*)>", svg):
            a = dict(re.findall(r"([\w-]+)='([^']*)'", m.group(2)))
            items.append((m.group(1), a.get("class", ""),
                          a.get("x") or a.get("cx") or a.get("x1") or "",
                          a.get("y") or a.get("cy") or a.get("y1") or "",
                          a.get("width") or a.get("r") or "",
                          a.get("height") or "",
                          (a.get("points") or a.get("d") or "")[:70]))
        out[name] = items
    return out


def main():
    ap = argparse.ArgumentParser(description="出力 HTML の比較")
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--fig", help="この図だけ図形の差分を出す")
    n = ap.parse_args()
    A = io.open(n.a, encoding="utf-8").read()
    B = io.open(n.b, encoding="utf-8").read()

    ta, tb = texts(A), texts(B)
    same_text = ta == tb
    print(f"<text> 要素数           : {len(ta)} / {len(tb)}")
    print(f"実効指定と中身が全一致  : {same_text}")
    if not same_text:
        bad = [(i, x, y) for i, (x, y) in enumerate(zip(ta, tb)) if x != y]
        print(f"  相違 {len(bad)} 件（先頭 5 件）")
        for i, x, y in bad[:5]:
            print(f"  #{i}\n    a: {x}\n    b: {y}")

    ca, _ = _text_canon(A)
    cb, _ = _text_canon(B)
    print(f"本体がバイト一致        : {ca == cb}"
          "   （<style> 以外・<text> は実効指定に正規化）")

    if n.fig or ca != cb:
        sa, sb = shapes(A, n.fig), shapes(B, n.fig)
        for k in sorted(set(sa) | set(sb)):
            x, y = sa.get(k, []), sb.get(k, [])
            if x == y:
                print(f"  図 {k:9} 図形 {len(x):3} 個  一致")
            else:
                print(f"  図 {k:9} 図形 {len(x):3} → {len(y):3} 個  ★差あり")
                d = [(i, p, q) for i, (p, q) in enumerate(zip(x, y)) if p != q]
                for i, p, q in d[:5]:
                    print(f"     #{i}\n       a: {p}\n       b: {q}")


if __name__ == "__main__":
    main()
