"""描画の検査：配置した図形の一覧（layout.Diagram）を調べる。

  D1  線の両端が、つながる図形の縁に乗っている。外部の参加者の箱は、縁か中に刺さっていればよい
  D2  線が、自分の両端以外の図形の箱（PAD だけ広げた範囲）を通らない（警告だけ）
  D3  図形の箱どうしが重ならない
  D4  線のラベルが図形の箱に重ならない（警告だけ）

止めるのは、線の行き先を取り違える D1 と、箱の字が読めなくなる D3 だけである。
D2・D4 は見た目の崩れなので、警告にして図を書き出す（D2 の線は render が色を変えて太く描く）。
どれもブックの誤りではなく配置の誤りである。どの図のどの線かを返す。
"""

import math

TOL = 1.0   # 縁に乗っているとみなす誤差
PAD = 2.0   # 線が箱をかすめたとみなす余白


def _on_rim(s, p) -> bool:
    dx, dy = abs(p[0] - s.x), abs(p[1] - s.y)
    if s.form == "circle":
        return abs(math.hypot(dx, dy) - s.hw) <= TOL
    if s.form == "diamond":
        return abs(dx + dy - s.hw) <= TOL
    inside = dx <= s.hw + TOL and dy <= s.hh + TOL
    return inside and (dx >= s.hw - TOL or dy >= s.hh - TOL)


def _in_box(s, p) -> bool:
    return abs(p[0] - s.x) <= s.hw + TOL and abs(p[1] - s.y) <= s.hh + TOL


def _cuts(a, b, box, pad) -> bool:
    """線分 a-b が、pad だけ広げた箱の内側を通るか（Liang-Barsky）。"""
    x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if p == 0:
            if q <= 0:
                return False
        else:
            t = q / p
            if p < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
    return t1 - t0 > 1e-9


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _where(e) -> str:
    sheet = "L1業務間の関係" if e.kind == "rel" else "フロー"
    return f"線 {e.id}" + (f"（シート「{sheet}」 行 {e.row}）" if e.row else "")


def crossings(d) -> list[tuple[int, str]]:
    """D2：(線の番号, 通っている図形の ID) の一覧。"""
    out = []
    for i, e in enumerate(d.edges):
        for s in d.shapes.values():
            if s.id in (e.src, e.dst):
                continue
            if any(_cuts(a, b, s.box(), PAD) for a, b in zip(e.points, e.points[1:])):
                out.append((i, s.id))
    return out


def check(d) -> tuple[list[str], list[str]]:
    """(止める違反, 警告) を返す。"""
    errors, warnings = [], []
    for e in d.edges:
        for end, name, p in (("元", e.src, e.points[0]), ("先", e.dst, e.points[-1])):
            s = d.shapes[name]
            ok = _in_box(s, p) if s.role == "ext" else _on_rim(s, p)
            if not ok:
                errors.append(f"D1 {d.name} {_where(e)}：{end}の端 ({p[0]:.1f}, {p[1]:.1f}) が「{name}」の縁に乗っていません")
    for i, sid in crossings(d):
        warnings.append(f"D2 {d.name} {_where(d.edges[i])}：「{sid}」の箱を通っています")
    shapes = list(d.shapes.values())
    for i, a in enumerate(shapes):
        for b in shapes[i + 1:]:
            if _overlap(a.box(), b.box()):
                errors.append(f"D3 {d.name}：「{a.id}」と「{b.id}」の箱が重なっています")
    for e in d.edges:
        if not e.label:
            continue
        lb = (e.label.x, e.label.y, e.label.x + e.label.w, e.label.y + e.label.h)
        for s in shapes:
            if _overlap(lb, s.box()):
                warnings.append(f"D4 {d.name} {_where(e)}：ラベル「{e.text}」が「{s.id}」に重なっています")
    return errors, warnings
