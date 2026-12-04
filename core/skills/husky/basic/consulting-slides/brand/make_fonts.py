"""fonts/ の同梱フォントを作り直す（スキルの作者向け。資料作りでは使わない）

  python brand/make_fonts.py NotoSansCJK-Regular.ttc NotoSansCJK-Bold.ttc gelasio-latin-400-normal.woff gelasio-latin-700-normal.woff

- Noto Sans CJK JP：TTC から JP の書体を取り出し、CP932 の範囲＋よく使う記号に絞る（各3.7MB前後）
- Gelasio：@fontsource/gelasio の latin の woff を TTF に戻す
要るもの：fonttools（pip install fonttools）
"""
import os
import sys

from fontTools import subset
from fontTools.ttLib import TTCollection, TTFont

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts")
RANGES = [(0x20, 0x7E), (0xA0, 0x17F), (0x2000, 0x206F), (0x20AC, 0x20AC), (0x2100, 0x22FF), (0x2460, 0x24FF),
          (0x2500, 0x25FF), (0x2600, 0x266F), (0x2700, 0x27BF), (0x3000, 0x30FF), (0x3200, 0x33FF), (0xFF00, 0xFFEF)]


def charset():
    chars = set()
    for hi in range(0x81, 0xFD):
        for lo in range(0x40, 0xFD):
            try:
                chars.update(bytes([hi, lo]).decode("cp932"))
            except UnicodeDecodeError:
                pass
    for a, b in RANGES:
        chars.update(chr(c) for c in range(a, b + 1))
    return sorted(ord(c) for c in chars if len(c) == 1)


def cjk(ttc, weight):
    col = TTCollection(ttc)
    f = [x for x in col.fonts if "JP" in x["name"].getDebugName(1)][0]
    tmp = os.path.join(OUT, "_tmp.otf")
    f.save(tmp)
    o = subset.Options()
    o.layout_features = ["kern", "palt", "vert", "vrt2", "liga", "locl", "ccmp"]
    o.name_IDs = ["*"]; o.name_languages = ["*"]; o.notdef_outline = True; o.hinting = False
    ft = TTFont(tmp)
    s = subset.Subsetter(o); s.populate(unicodes=charset()); s.subset(ft)
    dst = os.path.join(OUT, f"NotoSansCJKjp-{weight}-subset.otf")
    ft.save(dst); os.remove(tmp)
    print(dst, os.path.getsize(dst))


def gelasio(woff, weight):
    f = TTFont(woff); f.flavor = None
    dst = os.path.join(OUT, f"Gelasio-{weight}.ttf")
    f.save(dst)
    print(dst, os.path.getsize(dst))


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    cjk(sys.argv[1], "Regular"); cjk(sys.argv[2], "Bold")
    gelasio(sys.argv[3], "Regular"); gelasio(sys.argv[4], "Bold")
