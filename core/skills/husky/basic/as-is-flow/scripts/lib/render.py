# -*- coding: utf-8 -*-
"""描画（Layer 3）。座標 → SVG。

`class D` は BPMN の各要素を SVG に落としつつ、同時にグラフ（ノードの所属
Pool・フローの種別・矩形）を記録する。記録した内容を `lib/validate.py` が
不変則の機械検査に使う。

API は座標を引数で受ける（`d.task("t1", 490, y, ...)`）。座標を決めるのは
上流の `lib/layout.py` で、この層は受け取った位置に描くだけである。

**この層は色を知らない**（色は CSS クラス経由でトークンから来る）。
"""

import html as H
import re

# `_act` が Call Activity の ID バッジを描くために業務の意味（どの L2 が
# 実在するか）を参照している。「render は業務の意味を知らない」という層の
# 規律に反する唯一の箇所で、バッジ文字列は上流で決めるべきもの。
# stellar:debt(scope) render が data を参照している。upgrade: バッジ文字列を layout で確定させる
from data import PROCS, pid
import tokens

BOX = tokens.BOX


def esc(s):
    return H.escape(str(s), quote=False)


def txt(x, y, lines, cls, anchor="middle"):
    """図のテキスト。

    `cls` に既定値を置かない——役割の書き忘れをここで止めるため。

    **文字サイズと太さは属性で書かない。** cls に対応する CSS クラスが持ち、
    そのクラスはトークン定義から生成される。属性に書くと
    `var()` が効かず、意匠の単一定義から外れるため。
    行送りだけは tspan の dy として座標に焼くので、ここで数値を引く。
    """
    if isinstance(lines, str):
        lines = lines.split("\n")
    lh = tokens.line_height(cls)
    y0 = y - (len(lines) - 1) * lh / 2.0
    out = [f"<text x='{x:.1f}' y='{y0:.1f}' class='{cls}' "
           f"text-anchor='{anchor}' "
           f"dominant-baseline='middle'>"]
    for i, ln in enumerate(lines):
        out.append(f"<tspan x='{x:.1f}' dy='{0 if i == 0 else lh:.1f}'>{esc(ln)}</tspan>")
    out.append("</text>")
    return "".join(out)



#  BPMN ダイアグラム・ビルダ
#  描画と同時にグラフ（ノードの所属 Pool・フローの種別）を記録し、
#  §11 の BPMN 不変則を機械検査できる状態にする。
# =====================================================================

TASK_MARK = {"user": "user", "manual": "manual", "service": "service", "abstract": None}


class D:
    def __init__(self, w, h, fid=None):
        self.w, self.h, self.fid = w, h, fid
        self.L = {"pool": [], "edge": [], "node": [], "note": [], "top": []}
        self.n = {}
        self.flows = []
        self.paths = []
        self.labels = []
        self.captions = []       # 手置きのラベルの外形（重なり検査用）
        self.pools = {}

    # ---- containers -------------------------------------------------
    def pool(self, pid, x, y, w, lanes, label):
        h = sum(l[1] for l in lanes)
        self._pool_frame(x, y, w, h, label)
        centers, cy = {}, y
        pb, lb = BOX["pool_band_w"], BOX["lane_band_w"]
        for llab, lh_ in lanes:
            if cy > y:
                self.L["pool"].append(
                    f"<line x1='{x+pb}' y1='{cy}' x2='{x+w}' y2='{cy}' class='lane-sep'/>")
            self.L["pool"].append(
                f"<rect x='{x+pb}' y='{cy}' width='{lb}' height='{lh_}' class='laneband'/>")
            self.L["pool"].append(txt(x+pb+lb/2, cy+lh_/2,
                                      llab.split("\n"), cls="lanelab"))
            centers[llab] = cy + lh_/2.0
            cy += lh_
        self.n[pid] = dict(cx=x+w/2, cy=y+h/2, w=w, h=h, cat="pool", pool=pid)
        self.pools[pid] = dict(label=label, blackbox=False)
        return centers

    def blackbox(self, pid, x, y, w, h, label):
        self._pool_frame(x, y, w, h, label, black=True)
        pb = BOX["pool_band_w"]
        self.L["pool"].append(txt(x+pb+(w-pb)/2, y+h/2,
                                  "（内部工程は記述しない — 他の参加者の内部）",
                                  cls="bbnote"))
        self.n[pid] = dict(cx=x+w/2, cy=y+h/2, w=w, h=h, cat="blackbox", pool=pid)
        self.pools[pid] = dict(label=label, blackbox=True)

    def _pool_frame(self, x, y, w, h, label, black=False):
        c = "pool bb" if black else "pool"
        pb = BOX["pool_band_w"]
        self.L["pool"].append(
            f"<rect x='{x}' y='{y}' width='{w}' height='{h}' class='{c}'/>")
        self.L["pool"].append(
            f"<rect x='{x}' y='{y}' width='{pb}' height='{h}' class='poolband'/>")
        self.L["pool"].append(
            f"<text x='{x+pb/2}' y='{y+h/2}' class='poollab' text-anchor='middle' "
            f"dominant-baseline='middle' "
            f"transform='rotate(-90 {x+pb/2} {y+h/2})'>{esc(label)}</text>")

    # ---- activities -------------------------------------------------
    def task(self, name, cx, cy, lines, pool, kind="user", tone="norm", gap=None,
             w=BOX["task_w"], h=BOX["task_h"], proc=None):
        self._act(name, cx, cy, lines, pool, tone, gap, w, h, proc, "task",
                  mark=TASK_MARK[kind], tkind=kind)

    def call(self, name, cx, cy, lines, pool, l2, tone="norm", gap=None,
             w=BOX["call_w"], h=BOX["call_h"], proc=None):
        self._act(name, cx, cy, lines, pool, tone, gap, w, h, proc or l2, "call")
        self.n[name]["l2"] = l2

    def _act(self, name, cx, cy, lines, pool, tone, gap, w, h, proc, cat,
             mark=None, tkind=None):
        self._reg(name, cx, cy, w, h, cat, pool, tone, gap)
        self.n[name]["tkind"] = tkind
        self.n[name]["_label"] = "".join(lines) if not isinstance(lines, str) else lines
        cls = {"norm": cat, "est": cat + " est", "issue": cat + " issue",
               "gap": cat + " gap", "out": cat + " out"}[tone]
        x, y = cx-w/2, cy-h/2
        g = [f"<rect x='{x:.1f}' y='{y:.1f}' width='{w}' height='{h}' rx='10' class='{cls}'/>"]
        if cat == "call":
            g.append(f"<rect x='{x+3.5:.1f}' y='{y+3.5:.1f}' width='{w-7}' height='{h-7}' "
                     f"rx='7' class='{cls} inner'/>")
            if proc in PROCS:
                # ②の箱がどの L2（③のページ）を指すかを記号で追えるようにする
                g.append(txt(x+10, y+14, pid(proc), cls="idbadge", anchor="start"))
        if mark:
            g.append(self._mark(mark, x+9, y+8))
        g.append(txt(cx, cy+(3 if mark else 0), lines, cls="tasklab"))
        self.L["node"].append(
            f"<g class='pnode' data-proc='{proc}'>" + "".join(g) + "</g>" if proc
            else "".join(g))

    def _mark(self, mark, x, y):
        if mark == "user":
            return (f"<g class='amark' transform='translate({x:.1f},{y:.1f})'>"
                    f"<circle cx='4.2' cy='3.4' r='2.8'/><path d='M0 12 C0 7,8.4 7,8.4 12'/></g>")
        if mark == "manual":
            return (f"<g class='amark' transform='translate({x:.1f},{y:.1f})'>"
                    f"<path d='M0.5 10 L0.5 5.5 C0.5 3.6,3 3.6,3 5.5 L3 3.2 C3 1.3,5.5 1.3,5.5 3.2"
                    f" L5.5 4 C5.5 2.4,8 2.4,8 4 L8 10 Z'/></g>")
        return (f"<g class='amark' transform='translate({x:.1f},{y:.1f})'>"
                f"<circle cx='5' cy='6' r='3.4'/><circle cx='5' cy='6' r='1.2'/>"
                f"<path d='M5 0.6 L5 2.6 M5 9.4 L5 11.4 M0.2 6 L2.2 6 M7.8 6 L9.8 6'/></g>")

    # ---- gateways / events ------------------------------------------
    def gate(self, name, cx, cy, pool, kind="xor", label=None, r=BOX["gate_r"]):
        self._reg(name, cx, cy, 2*r, 2*r, "gate", pool, "norm", None)
        self.n[name]["gkind"] = kind
        pts = f"{cx},{cy-r} {cx+r},{cy} {cx},{cy+r} {cx-r},{cy}"
        self.L["node"].append(f"<polygon points='{pts}' class='gate'/>")
        sym = "&#215;" if kind == "xor" else "+"
        self.L["node"].append(
            f"<text x='{cx}' y='{cy}' class='gatesym' text-anchor='middle' "
            f"dominant-baseline='central'>{sym}</text>")
        if label:
            self.L["node"].append(
                txt(cx, cy-r-tokens.METRIC["gate_label_gap"], label, cls="evlab"))

    def ev(self, name, cx, cy, pool, kind="start", etype=None, label=None,
           tone="norm", gap=None, r=BOX["event_r"]):
        self._reg(name, cx, cy, 2*r, 2*r, "event", pool, tone, gap)
        self.n[name]["ekind"] = kind
        self.n[name]["etype"] = etype
        cls = {"start": "ev-start", "mid": "ev-mid", "end": "ev-end"}[kind]
        if tone == "issue":
            cls += " issue"
        elif tone == "est":
            cls += " est"
        self.L["node"].append(f"<circle cx='{cx}' cy='{cy}' r='{r}' class='{cls}'/>")
        if kind == "mid":
            self.L["node"].append(
                f"<circle cx='{cx}' cy='{cy}' r='{r-4}' class='{cls} inner'/>")
        if etype and etype != "none":
            self.L["node"].append(self._etype(etype, cx, cy))
        if label:
            self.L["node"].append(txt(cx, cy+r+tokens.METRIC["ev_label_gap"],
                                      label.split("\n"), cls="evlab"))

    def _etype(self, t, cx, cy):
        if t == "timer":
            return (f"<g class='emark' transform='translate({cx:.1f},{cy:.1f})'>"
                    f"<circle cx='0' cy='0' r='8'/><path d='M0 -5.6 L0 0 L4 2.4'/>"
                    f"<path d='M0 -8 L0 -6.6 M0 6.6 L0 8 M-8 0 L-6.6 0 M6.6 0 L8 0'/></g>")
        if t == "message":
            return (f"<g class='emark' transform='translate({cx:.1f},{cy:.1f})'>"
                    f"<rect x='-7.5' y='-5.5' width='15' height='11'/>"
                    f"<path d='M-7.5 -5.5 L0 1 L7.5 -5.5'/></g>")
        return (f"<g class='emark' transform='translate({cx:.1f},{cy:.1f})'>"
                f"<rect x='-6' y='-7.5' width='12' height='15'/>"
                f"<path d='M-3.6 -3.6 L3.6 -3.6 M-3.6 0 L3.6 0 M-3.6 3.6 L3.6 3.6'/></g>")

    # ---- data / notes -----------------------------------------------
    def store(self, name, cx, cy, lines, tone="norm",
              w=BOX["store_w"], h=BOX["store_h"], gap=None):
        self._reg(name, cx, cy, w, h, "store", None, tone, gap)
        x, y = cx-w/2, cy-h/2
        rx, ry = w/2, BOX["store_ry"]
        cls = "store" + ("" if tone == "norm" else " " + tone)
        d = (f"M{x:.1f},{y+ry:.1f} A{rx:.1f},{ry:.1f} 0 0 1 {x+w:.1f},{y+ry:.1f} "
             f"L{x+w:.1f},{y+h-ry:.1f} A{rx:.1f},{ry:.1f} 0 0 1 {x:.1f},{y+h-ry:.1f} Z")
        self.L["node"].append(f"<path d='{d}' class='{cls}'/>")
        self.L["node"].append(
            f"<path d='M{x:.1f},{y+ry:.1f} A{rx:.1f},{ry:.1f} 0 0 0 {x+w:.1f},{y+ry:.1f}' "
            f"class='{cls} lid'/>")
        self.L["node"].append(txt(cx, cy+4, lines, cls="storelab"))

    def dobj(self, name, cx, cy, lines, tone="norm",
             w=BOX["dobj_w"], h=BOX["dobj_h"], gap=None):
        self._reg(name, cx, cy, w, h, "dobj", None, tone, gap)
        x, y = cx-w/2, cy-h/2
        f = BOX["dobj_fold"]
        cls = "dobj" + ("" if tone == "norm" else " " + tone)
        d = (f"M{x:.1f},{y:.1f} L{x+w-f:.1f},{y:.1f} L{x+w:.1f},{y+f:.1f} "
             f"L{x+w:.1f},{y+h:.1f} L{x:.1f},{y+h:.1f} Z")
        self.L["node"].append(f"<path d='{d}' class='{cls}'/>")
        self.L["node"].append(
            f"<path d='M{x+w-f:.1f},{y:.1f} L{x+w-f:.1f},{y+f:.1f} L{x+w:.1f},{y+f:.1f}' "
            f"class='{cls} fold'/>")
        self.L["node"].append(txt(cx, cy+6, lines, cls="storelab"))

    def note(self, name, cx, cy, lines, attach=None, tone="norm",
             w=BOX["note_w"], h=BOX["note_h"], aside="top"):
        self._reg(name, cx, cy, w, h, "note", None, tone, None)
        x, y = cx-w/2, cy-h/2
        cls = "anno" + ("" if tone == "norm" else " " + tone)
        self.L["note"].append(
            f"<rect x='{x:.1f}' y='{y:.1f}' width='{w}' height='{h}' class='{cls}'/>")
        self.L["note"].append(
            f"<path d='M{x+8:.1f},{y:.1f} L{x:.1f},{y:.1f} L{x:.1f},{y+h:.1f} "
            f"L{x+8:.1f},{y+h:.1f}' class='{cls} bracket'/>")
        self.L["note"].append(txt(cx+4, cy, lines, cls="annolab"))
        if attach:
            ax, ay = self.anchor(attach, aside)
            if aside in ("left", "right"):
                sx, sy = (x+w if ax > cx else x), cy
            else:
                sx, sy = cx, (y if ay < y else y+h)
            self.L["note"].append(
                f"<line x1='{sx:.1f}' y1='{sy:.1f}' x2='{ax:.1f}' y2='{ay:.1f}' "
                f"class='annoline'/>")
            self.n[name]["_lead"] = ((sx, sy), (ax, ay))
            self.n[name]["_attach"] = attach

    def _reg(self, name, cx, cy, w, h, cat, pool, tone, gap):
        if name in self.n:
            raise SystemExit(f"[{self.fid}] ノード名の重複: {name}")
        self.n[name] = dict(cx=cx, cy=cy, w=w, h=h, cat=cat, pool=pool,
                            tone=tone, gap=gap)

    # ---- flows ------------------------------------------------------
    def anchor(self, name, side, off=0.0):
        d = self.n[name]
        cx, cy, w, h = d["cx"], d["cy"], d["w"], d["h"]
        return {"top": (cx+off, cy-h/2), "bottom": (cx+off, cy+h/2),
                "left": (cx-w/2, cy+off), "right": (cx+w/2, cy+off)}[side]

    def flow(self, a, b, sa="right", sb="left", kind="seq", label=None, mid=None,
             oa=0.0, ob=0.0, default=False, tone="norm", gap=None):
        x1, y1 = self.anchor(a, sa, oa)
        x2, y2 = self.anchor(b, sb, ob)
        pts = [(x1, y1)] + list(mid or []) + [(x2, y2)]
        self.flows.append(dict(a=a, b=b, kind=kind, label=label, default=default,
                               tone=tone, gap=gap))
        self.paths.append(dict(a=a, b=b, kind=kind, pts=pts))
        cls = {"seq": "f-seq", "msg": "f-msg", "data": "f-data"}[kind]
        if tone != "norm":
            cls += " " + tone
        p = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        self.L["edge"].append(f"<polyline points='{p}' class='{cls}'{self.mk(cls)}/>")
        if default:
            self.L["edge"].append(self._slash(pts))
        if label:
            self._flowlab(pts, label)

    def _slash(self, pts):
        (x1, y1), (x2, y2) = pts[0], pts[1]
        dx, dy = x2-x1, y2-y1
        n = (dx*dx+dy*dy) ** 0.5 or 1.0
        ux, uy = dx/n, dy/n
        px, py = x1+ux*24, y1+uy*24
        return (f"<line x1='{px-uy*7-ux*7:.1f}' y1='{py+ux*7-uy*7:.1f}' "
                f"x2='{px+uy*7+ux*7:.1f}' y2='{py-ux*7+uy*7:.1f}' class='f-default'/>")

    def _flowlab(self, pts, label):
        n = len(pts)
        mx, my = pts[n//2]
        if n % 2 == 0:
            ax, ay = pts[n//2-1]
            mx, my = (mx+ax)/2, (my+ay)/2
        ls = label.split("\n")
        # 下敷きの大きさは文字列からの見積り（余白は src/tokens.toml の [metric]）
        fs = tokens.size("flowlab")
        wd = max(tokens.text_w(l, fs) for l in ls) + tokens.METRIC["flowlab_pad_x"]
        ht = len(ls)*tokens.line_height("flowlab") + tokens.METRIC["flowlab_pad_y"]
        self.labels.append(dict(cx=mx, cy=my, w=wd, h=ht, cat="flowlabel"))
        self.L["edge"].append(
            f"<rect x='{mx-wd/2:.1f}' y='{my-ht/2:.1f}' width='{wd:.1f}' "
            f"height='{ht:.1f}' rx='3' class='flowlabbg'/>")
        self.L["edge"].append(txt(mx, my, ls, cls="flowlab"))

    # ---- generic (tree / legend) ------------------------------------
    def box(self, x, y, w, h, lines, cls="hbox", lab="treelab", proc=None,
            anchor_id=None, anchor="middle", pad=15.0):
        """汎用の箱（ツリー・凡例）。`pad` は箱の内側の左右の余白。

        `anchor='start'` でラベルを左寄せにする。①マップの L2 のように
        **同じ幅の箱を縦に積んで一覧させる**箱では、中央寄せだと名前の長さの
        違いで ID の位置が行ごとにずれ、縦に目で追えなくなるため。
        """
        tx = {"start": x + pad, "end": x + w - pad}.get(anchor, x + w / 2)
        g = (f"<rect x='{x}' y='{y}' width='{w}' height='{h}' rx='8' class='{cls}'/>"
             + txt(tx, y+h/2, lines, cls=lab, anchor=anchor))
        if proc:
            g = f"<g class='pnode' data-proc='{proc}'>{g}</g>"
        self.L["node"].append(g)

    def label(self, x, y, lines, cls="treelab", anchor="middle"):
        # 手置きの図のラベルは外形を記録する（`check_caption_overlap` が使う）。
        # 手置きの座標はサイズを上げたときに黙って重なるので、機械に見せる
        ls = lines.split("\n") if isinstance(lines, str) else list(lines)
        fs, lh = tokens.size(cls), tokens.line_height(cls)
        w = max((tokens.text_w(l, fs) for l in ls), default=0.0)
        h = (len(ls) - 1) * lh + fs
        cx = {"middle": x, "start": x + w / 2.0}.get(anchor, x - w / 2.0)
        self.captions.append(dict(cx=cx, cy=y, w=w, h=h, cls=cls,
                                  text=" / ".join(ls)))
        self.L["top"].append(txt(x, y, lines, cls=cls, anchor=anchor))

    def line(self, x1, y1, x2, y2, cls="hconn"):
        self.L["edge"].append(
            f"<line x1='{x1}' y1='{y1}' x2='{x2}' y2='{y2}' class='{cls}'/>")

    def raw(self, pts, cls="f-seq"):
        p = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        self.L["edge"].append(f"<polyline points='{p}' class='{cls}'{self.mk(cls)}/>")

    def mk(self, cls):
        """矢尻の marker を属性として付ける。marker の id は図ごとに一意にする。

        CSS 側（.f-seq{marker-end:url(#ar-seq)}）で指定すると、同一 id の marker が
        全 SVG に重複するため、ブラウザは文書内で最初に見つけた marker を引く。
        1 ページ 1 表示（他ページは display:none）の構成では、その最初の marker が
        非表示のページに属していると矢尻が描かれない。属性＋一意 id で参照を
        各 SVG の内側に閉じる。
        """
        base = {"f-seq": "ar-seq", "f-msg": "ar-msg", "f-data": "ar-data"}
        parts = cls.split()
        end = base.get(parts[0])
        if not end:
            return ""
        if "est" in parts:
            end = {"ar-seq": "ar-est", "ar-data": "ar-datae"}.get(end, end)
        out = f" marker-end='url(#{end}-{self.fid})'"
        if parts[0] == "f-msg":
            out += f" marker-start='url(#dot-msg-{self.fid})'"
        return out

    # ---- output -----------------------------------------------------
    def svg(self, title=""):
        f = self.fid
        defs = (
            "<defs>"
            f"<marker id='ar-seq-{f}' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='8'"
            " markerHeight='8' orient='auto'><path d='M0,0 L10,5 L0,10 z' class='m-seq'/></marker>"
            f"<marker id='ar-est-{f}' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='8'"
            " markerHeight='8' orient='auto'><path d='M0,0 L10,5 L0,10 z' class='m-est'/></marker>"
            f"<marker id='ar-msg-{f}' viewBox='0 0 12 12' refX='10' refY='6' markerWidth='10'"
            " markerHeight='10' orient='auto'><path d='M1,1 L11,6 L1,11 z' class='m-msg'/></marker>"
            f"<marker id='dot-msg-{f}' viewBox='0 0 10 10' refX='5' refY='5' markerWidth='7'"
            " markerHeight='7'><circle cx='5' cy='5' r='3.6' class='m-msgdot'/></marker>"
            f"<marker id='ar-data-{f}' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='7'"
            " markerHeight='7' orient='auto'><path d='M0,1 L9,5 L0,9' class='m-data'/></marker>"
            f"<marker id='ar-datae-{f}' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='7'"
            " markerHeight='7' orient='auto'><path d='M0,1 L9,5 L0,9' class='m-datae'/></marker>"
            "</defs>")
        order = ["pool", "edge", "node", "note", "top"]
        body = defs + "".join("".join(self.L[k]) for k in order)
        t = f"<title>{esc(title)}</title>" if title else ""
        return (f"<svg class='bpmn' viewBox='0 0 {self.w} {self.h}' "
                f"width='{self.w}' height='{self.h}' "
                f"xmlns='http://www.w3.org/2000/svg' role='img'>{t}{body}</svg>")



# =====================================================================
#  出力の pretty-print
#
#  目的は「HTML を編集できるようにすること」ではなく、**版間の diff を
#  読めるようにすること**。出力は生成物であり、誰も直接編集しない。
#
#  唯一の制約は「入れた空白がレンダリングを変えないこと」。そこで、
#  子要素のあいだの空白が無視される要素（CONTAINERS）の内側でだけ改行する。
#  それ以外の要素——<p>・<td>・<li>・<text> など、インライン内容を持つもの——の
#  内側には一切触らない。<b>foo</b><b>bar</b> のあいだに改行を入れると
#  空白が 1 つ描かれてしまうため、そこは分けてはいけない。
# =====================================================================

# 子のあいだの空白が無視される要素。ここの内側だけ改行してよい
CONTAINERS = frozenset(
    "html head body div section nav header figure ol ul details "
    "table thead tbody tr svg defs g".split())

# 中身が生テキストの要素（`<` を含みうるので、閉じタグまで素通しで読む）
RAW_TEXT = frozenset(["style", "script"])

# 閉じタグを持たない要素
VOID = frozenset("meta br hr img input link".split())

INDENT = " "


def _tokens(doc):
    """HTML を「タグ 1 つ」または「タグのあいだのテキスト 1 塊」に切る。

    連結すると必ず元の文字列に戻る（pretty-print が空白を足すだけであることの
    根拠になるので、この性質は `pretty()` 側で assert している）。
    """
    out, i, n = [], 0, len(doc)
    while i < n:
        if doc[i] != "<":
            j = doc.find("<", i)
            j = n if j < 0 else j
            out.append(doc[i:j])
            i = j
            continue
        # タグ。属性値の中の > に引っかからないよう引用符を見る
        j, q = i + 1, ""
        while j < n:
            c = doc[j]
            if q:
                if c == q:
                    q = ""
            elif c in "\"'":
                q = c
            elif c == ">":
                break
            j += 1
        tag = doc[i:j+1]
        out.append(tag)
        i = j + 1
        m = re.match(r"<([A-Za-z][\w-]*)", tag)
        if m and m.group(1).lower() in RAW_TEXT:
            close = f"</{m.group(1).lower()}>"
            k = doc.find(close, i)
            if k >= 0:
                out.append(doc[i:k])      # 生テキストは 1 塊のまま
                out.append(close)
                i = k + len(close)
    return out


def _breakable(toks):
    """改行を入れてよい要素を、開始タグの位置ごとに決める。

    条件は 2 つ。**タグ名が CONTAINERS にあること**と、**直下に文字（非空白の
    テキスト）を持たないこと**。後者が要る理由は `<div class='lead'>` である
    ——これは文章と <b> が交互に並ぶ要素で、そのあいだに改行を入れると空白が
    1 つ描かれてしまう。「箱だけを子に持つ要素」に限れば、あいだの空白は
    どのブラウザでも無視される。
    """
    ok, stack = {}, []
    for i, t in enumerate(toks):
        m = re.match(r"</?([A-Za-z][\w-]*)", t)
        if not m:                                   # テキスト
            if stack and t.strip():
                stack[-1][2] = True
            continue
        name = m.group(1).lower()
        if t.startswith("</"):
            while stack:
                j, nm, has_text = stack.pop()
                ok[j] = nm in CONTAINERS and not has_text
                if nm == name:
                    break
        elif not (name in VOID or t.endswith("/>")):
            stack.append([i, name, False])
    while stack:
        j, nm, has_text = stack.pop()
        ok[j] = nm in CONTAINERS and not has_text
    return ok


def pretty(doc):
    """決定論的に整形する。空白を足すだけで、1 文字も変えない・落とさない。"""
    toks = _tokens(doc)
    assert "".join(toks) == doc, "トークン化が元の文字列を保っていない"
    ok = _breakable(toks)
    out, depth, inline = [], 0, []
    for i, t in enumerate(toks):
        m = re.match(r"</?([A-Za-z][\w-]*)", t)
        name = m.group(1).lower() if m else None
        opening = bool(m) and not t.startswith("</")
        closing = bool(m) and t.startswith("</")
        void = name in VOID or t.endswith("/>")

        if inline:                                   # 触らない要素の内側：素通し
            out.append(t)
            if opening and name == inline[-1] and not void:
                inline.append(name)
            elif closing and name == inline[-1]:
                inline.pop()
            continue

        if closing:
            depth = max(0, depth - 1)
        out.append("\n" + INDENT * depth)
        out.append(t)
        if opening and not void:
            if ok.get(i):
                depth += 1
            else:
                inline.append(name)                  # ここから内側は触らない
    return "".join(out).lstrip("\n")
