# -*- coding: utf-8 -*-
"""意匠トークン。

`src/tokens.toml` を読み、**2 つの消費者**に同じ定義を供給する層。

                     ┌──────────────────┐
                     │  src/tokens.toml │   意匠を変えたい人が触る唯一の場所
                     └────────┬─────────┘
                              │ lib/tokens.py
                  ┌───────────┴───────────┐
                  ▼                       ▼
       :root{--fs-tasklab:11px;…}   layout / render が使う数値
       （CSS として出力）             （箱の寸法・折返し計算）

図のフォントサイズが両方に出てくるのは、レイアウトが**箱の寸法を決めるために
文字寸法を知る必要がある**ためで、片方に寄せられない。

SVG のテキストには `font-size` 属性を出さない。属性には `var()` が効かないので、
役割ごとの CSS クラスに寄せ、そのクラスの font-size をここから出力する（§6.4）。

サイズの段は**本文 5 段・図 4 段**しか無い。図の役割クラス（20 個）は
`[type.svg]` でそのうちの 1 段を指すだけで、独自の px を持たない——
役割が増えても段は増えないので、段数が静かに膨らむことがない。
"""

import tomllib
import unicodedata

import paths

with open(paths.find("tokens.toml"), "rb") as _fp:
    T = tomllib.load(_fp)

COLOR = T["color"]
ROWS = T["css"]["rows"]

# `rows` に載っていない色トークンは CSS に出ない——値は定義されているのに
# `var()` が解決できず、その要素だけ色が消える。足したときに気づけないので
# ロード時に照合する（light / dark の集合が一致することも併せて見る）
_ROWED = {k for row in ROWS for k in row}
for _side in ("light", "dark"):
    _miss = set(COLOR[_side]) - _ROWED
    if _miss:
        raise SystemExit(f"[tokens] [css].rows に無い色トークン（CSS に出ない）："
                         f"{sorted(_miss)}")
    _extra = _ROWED - set(COLOR[_side])
    if _extra:
        raise SystemExit(f"[tokens] [color.{_side}] に無い色トークンが rows にある："
                         f"{sorted(_extra)}")

TYPE = T["type"]
DOC = TYPE["doc"]                    # 本文の 5 段（px）
NAV = TYPE["nav"]                    # 目次の 2 段（px）。本文とは別の軸
FIG = TYPE["fig"]                    # 図の 4 段（px）。段名 → 値
ROLE = TYPE["svg"]                   # 図の役割 → 段名
WEIGHT = T["weight"]["svg"]          # 図の太さ。役割 → 値
BOX = T["box"]                       # 図形の既定寸法
METRIC = T["metric"]                 # 文字寸法の近似係数
SPACE = T["space"]                   # 配置の間隔

# 役割 → px。段を 1 段だけ引くので、役割ごとに px が散ることが起きない
SVG = {role: FIG[step] for role, step in ROLE.items()}

_LH = TYPE["fig_line_height"]        # 図の行送り（サイズに対する倍率）


def line_height(cls):
    """役割クラスの行送り（px）。`txt()` が tspan の dy に使う。

    サイズに比例させる。固定 px にすると、サイズを上げたときに行が
    詰まって重なる——サイズと行送りは別々に決められる値ではない。
    """
    return round(SVG[cls] * _LH, 2)


def size(cls):
    """役割クラスの文字サイズ（px）。レイアウトが箱の寸法に使う。"""
    return SVG[cls]


def text_w(s, fs):
    """文字列の描画幅の見積り。全角／半角の 2 値近似。

    箱の寸法（layout）と条件ラベルの下敷き（render）が同じ見積りを使う。
    別々に持つと、片方だけ合っていて片方が溢れる状態が作れてしまう。
    """
    full, half = METRIC["fullwidth"] * fs, METRIC["halfwidth"] * fs
    return sum(full if unicodedata.east_asian_width(c) in "WFA" else half
               for c in s)


def _num(v):
    """CSS に出す数値。11.0 は 11 と書く（トークン化の前後で出力を変えない）。"""
    return f"{v:g}"


def _decls(palette, indent):
    """`:root` の中身。`tokens.toml` の [css].rows の行編成をそのまま使う。"""
    return "\n".join(indent + " ".join(f"--{k}:{palette[k]};" for k in row)
                     for row in ROWS)


def root_css():
    """`:root`（light）と `prefers-color-scheme:dark` の上書きを組む。

    色は light/dark の 2 系統。サイズは 1 系統なので light 側にだけ出す。
    """
    return (":root{\n"
            + _decls(COLOR["light"], " ") + "\n"
            + _type_vars()
            + "}\n"
            "@media (prefers-color-scheme:dark){\n"
            " :root{\n"
            + _decls(COLOR["dark"], "  ") + "\n"
            " }\n"
            "}")


def _type_vars():
    """本文・図のサイズを CSS 変数として出す。

    本文側（--fs-doc-*）は分類 A に近い：出力 HTML の :root を書き換えれば
    ブラウザ上で即反映される（本文はブラウザが流し直すため）。
    図側（--fs-*）は分類 B：座標が既に焼かれているので、値を変えたら
    `python3 build.py` を回さないと箱と文字が合わなくなる。
    """
    o = [" /* 本文のサイズ（5 段）。ここは書き換えれば"
         "再ビルドなしで即反映される */"]
    o.append(f" --lh-body:{_num(TYPE['line_height'])};")
    o.append(" " + " ".join(f"--fs-{k}:{_num(v)}px;" for k, v in DOC.items()))
    o.append(" /* 目次のサイズ（2 段）。本文ではなく幅 340px の列に対して決める */")
    o.append(" " + " ".join(f"--fs-nav-{k}:{_num(v)}px;" for k, v in NAV.items()))
    o.append(" /* 図のサイズ（4 段）。変えたら再ビルドが必要"
             "（分類 B。箱の寸法の入力） */")
    o.append(" " + " ".join(f"--fs-fig-{k}:{_num(v)}px;" for k, v in FIG.items()))
    return "\n".join(o) + "\n"


def svg_text_css():
    """図のテキストの役割クラス。font-size と font-weight をトークンから出す。

    段ごとにまとめて 1 セレクタで出す。出力 CSS を読んだ人が「図の文字は
    4 段しかない」を目で確かめられる形にしておくため。
    """
    o = ["/* ---- SVG text roles（lib/tokens.py が src/tokens.toml から生成）"
         " ---- */"]
    for step in FIG:
        roles = [r for r, s_ in ROLE.items() if s_ == step]
        if roles:
            o.append(",".join("." + r for r in roles)
                     + f"{{font-size:var(--fs-fig-{step})}}")
    o.append("/* 太さは役割ごと（[weight.svg]） */")
    o.append("".join(f".{r}{{font-weight:{w}}}" for r, w in WEIGHT.items()))
    return "\n".join(o)


def css():
    """出力 HTML の `<style>` に入る CSS 全体。"""
    static = paths.find("styles.css").read_text(encoding="utf-8")
    return "\n" + root_css() + "\n" + static + svg_text_css() + "\n"


def js():
    return "\n" + paths.find("app.js").read_text(encoding="utf-8")
