"""配置：モデルから、座標を持った図形の一覧（Diagram）を作る。

ここで決めるのは位置だけで、色や線の種類は render が決める。
描画の検査（drawcheck）はこの一覧をそのまま調べるので、SVG を読み直さない。

L2 の業務フロー図
  列     戻りの線（深さ優先探索で見つけた逆向きの線）を外し、残りの順序の線で最長路の長さを列にする
  レーン  (参加者, レーン) を最初に出た順に上から並べる。同じレーン・同じ列に複数あれば段を分け、
         本線（既定の線、無ければ最初の線を辿った道）を上の段に置く
  外部   上の帯に置き、つながるノードの真上に来るようにする
  線     直角に曲げる。戻りの線はレーンの余白を通す
L1業務間の関係の図
  L1 ごとに 1 行で、入りの相手 → L1 → 出の相手を並べる。行どうしは線で結ばない（#3064）
  相手は行ごとに箱を作り、別の L1 なら参照の箱にする。線はまっすぐ横に引く
"""

from collections import defaultdict
from dataclasses import dataclass, field

COLW = 190
ROWH = 120
POOL_W = 28
LANE_W = 100
TASK_W, TASK_H = 140, 56
EV_R = 18
GW_H = 22
BAND_H = 44
TOP = 20


def tw(s: str, size: float) -> float:
    """文字列のおおよその幅。全角は 1 字 = size、半角は 0.58 字。"""
    return sum(size if ord(c) > 0x2000 else size * 0.58 for c in s)


@dataclass
class Shape:
    id: str
    form: str      # rect / diamond / circle
    role: str      # node / ext（L2 の外部の参加者）/ l1 / outside（L1 図のスコープの外）/ ref（L1 図の、別の L1 への参照）
    x: float       # 中心
    y: float
    hw: float      # 幅・高さの半分
    hh: float
    text: str = ""  # 描く名前。空なら id（L1 図の相手の箱は、id を行ごとに分けるので名前を別に持つ）

    def box(self):
        return (self.x - self.hw, self.y - self.hh, self.x + self.hw, self.y + self.hh)


@dataclass
class Label:
    x: float       # 背景の矩形
    y: float
    w: float
    h: float
    tx: float      # 文字の位置
    ty: float
    anchor: str


@dataclass
class Edge:
    id: str
    src: str
    dst: str
    kind: str      # seq / msg / rel
    points: list
    conf: str = ""
    default: bool = False
    text: str = ""
    row: int = 0
    label: Label | None = None


@dataclass
class Diagram:
    name: str
    width: float = 0
    height: float = 0
    shapes: dict = field(default_factory=dict)
    edges: list = field(default_factory=list)
    lanes: list = field(default_factory=list)   # {"participant", "lane", "top", "height"}
    pools: list = field(default_factory=list)   # {"name", "top", "bottom"}


def node_half(kind: str):
    if kind.startswith("作業"):
        return TASK_W / 2, TASK_H / 2
    if kind.startswith("分岐"):
        return GW_H, GW_H
    return EV_R, EV_R


def node_form(kind: str) -> str:
    if kind.startswith("作業"):
        return "rect"
    return "diamond" if kind.startswith("分岐") else "circle"


def _rank(nodes, seq, starts):
    """戻りの線の番号の集合と、ノード → 列 を返す。"""
    out = defaultdict(list)
    for i, f in enumerate(seq):
        out[f["src"]].append(i)
    back: set[int] = set()
    state: dict[str, int] = {}

    def dfs(v):
        state[v] = 1
        for i in out[v]:
            w = seq[i]["dst"]
            if state.get(w) == 1:
                back.add(i)
            elif w not in state:
                dfs(w)
        state[v] = 2

    for s in starts + list(nodes):
        if s not in state:
            dfs(s)
    rank = {v: 0 for v in nodes}
    indeg = defaultdict(int)
    for i, f in enumerate(seq):
        if i not in back:
            indeg[f["dst"]] += 1
    queue = [v for v in nodes if indeg[v] == 0]
    while queue:
        v = queue.pop(0)
        for i in out[v]:
            if i in back:
                continue
            w = seq[i]["dst"]
            rank[w] = max(rank[w], rank[v] + 1)
            indeg[w] -= 1
            if indeg[w] == 0:
                queue.append(w)
    return out, back, rank


def layout_l2(l2: dict) -> Diagram:
    order = [n["id"] for n in l2["nodes"]]
    nodes = {n["id"]: n for n in l2["nodes"]}
    seq = [f for f in l2["flows"] if f["kind"] == "順序"]
    msgs = [f for f in l2["flows"] if f["kind"] == "メッセージ"]
    starts = [i for i in order if nodes[i]["kind"].startswith("開始")]
    out, back, rank = _rank(nodes, seq, starts)

    main: set[str] = set()
    v = starts[0] if starts else None
    while v and v not in main:
        main.add(v)
        cand = [i for i in out[v] if i not in back]
        if not cand:
            break
        v = seq[next((i for i in cand if seq[i]["default"]), cand[0])]["dst"]

    lanes: list[tuple[str, str]] = []
    for i in order:
        key = (nodes[i]["participant"], nodes[i]["lane"])
        if key not in lanes:
            lanes.append(key)
    cells = defaultdict(list)
    for i in order:
        cells[(nodes[i]["participant"], nodes[i]["lane"], rank[i])].append(i)
    sub = {}
    nsub = defaultdict(lambda: 1)
    for (p, ln, _), ids in cells.items():
        ids.sort(key=lambda i: (i not in main, order.index(i)))
        for k, i in enumerate(ids):
            sub[i] = k
        nsub[(p, ln)] = max(nsub[(p, ln)], len(ids))

    ncols = max(rank.values()) + 1
    x0 = POOL_W + LANE_W + 30 + COLW / 2

    def cx_of(i):
        return x0 + rank[i] * COLW

    def lane_of(i):
        return (nodes[i]["participant"], nodes[i]["lane"])

    def split(f):
        """メッセージの線を (外部の名前, ノードID, 外から入るか) にする。"""
        if f["src"] in nodes:
            return f["dst"], f["src"], False
        return f["src"], f["dst"], True

    # メッセージの線の x。真上に別のノードがあるときは、列の右端を通ってから降りる
    ext: dict[str, list[str]] = defaultdict(list)
    for f in msgs:
        name, node, _ = split(f)
        ext[name].append(node)
    msg_x: list[tuple[float, bool]] = []
    seen = defaultdict(int)
    for f in msgs:
        name, node, _ = split(f)
        k = seen[node]
        seen[node] += 1
        mine = (lanes.index(lane_of(node)), sub[node])
        blocked = any(rank[o] == rank[node] and (lanes.index(lane_of(o)), sub[o]) < mine for o in order if o != node)
        if blocked:
            msg_x.append((cx_of(node) + COLW / 2 - 20 - k * 8, True))
        else:
            msg_x.append((cx_of(node) + (k * 14 - 7 if ext[name].count(node) > 1 else 0), False))

    # 外部の箱は、自分につながる線がすべて収まる幅にし、重ならないように帯を分ける
    bands: list[list[tuple[float, float]]] = []
    ext_box = {}
    for name in ext:
        xs = [x for f, (x, _) in zip(msgs, msg_x) if name in (f["src"], f["dst"])]
        lw = max(tw(name, 13) + 30, 120)
        a, b = min(xs) - 60, max(xs) + 60
        if b - a < lw:
            m = (a + b) / 2
            a, b = m - lw / 2, m + lw / 2
        for bi, band in enumerate(bands):
            if all(b + 10 < s or a > e + 10 for s, e in band):
                band.append((a, b))
                break
        else:
            bands.append([(a, b)])
            bi = len(bands) - 1
        ext_box[name] = (a, b, bi)
    y_lanes = TOP + (len(bands) * (BAND_H + 12) + 70 if bands else 0)

    d = Diagram(name=l2["id"])
    lane_top = {}
    y = y_lanes
    for key in lanes:
        lane_top[key] = y
        d.lanes.append({"participant": key[0], "lane": key[1], "top": y, "height": nsub[key] * ROWH})
        y += nsub[key] * ROWH
    for p in dict.fromkeys(k[0] for k in lanes):
        ks = [k for k in lanes if k[0] == p]
        d.pools.append({"name": p, "top": lane_top[ks[0]], "bottom": lane_top[ks[-1]] + nsub[ks[-1]] * ROWH})
    d.height = y + 20
    d.width = max(x0 + (ncols - 1) * COLW + COLW / 2 + 30, max((b for a, b, _ in ext_box.values()), default=0) + 20)

    for i in order:
        hw, hh = node_half(nodes[i]["kind"])
        d.shapes[i] = Shape(i, node_form(nodes[i]["kind"]), "node", cx_of(i),
                            lane_top[lane_of(i)] + sub[i] * ROWH + ROWH / 2 - 10, hw, hh)
    for name, (a, b, bi) in ext_box.items():
        d.shapes[name] = Shape(name, "rect", "ext", (a + b) / 2, TOP + bi * (BAND_H + 12) + BAND_H / 2,
                               (b - a) / 2, BAND_H / 2)

    def port(i, side):
        s = d.shapes[i]
        return {"r": (s.x + s.hw, s.y), "l": (s.x - s.hw, s.y), "t": (s.x, s.y - s.hh), "b": (s.x, s.y + s.hh)}[side]

    def rim_y(i, off, below):
        """ノードの中心から横に off ずれた位置の、上か下の縁の y。"""
        s = d.shapes[i]
        if s.form == "rect":
            dy = s.hh
        elif s.form == "circle":
            dy = (s.hh ** 2 - off ** 2) ** 0.5
        else:
            dy = s.hh - abs(off)
        return s.y + dy if below else s.y - dy

    back_count = defaultdict(int)
    for idx, f in enumerate(seq):
        s, t = f["src"], f["dst"]
        S, T = d.shapes[s], d.shapes[t]
        sgw, tgw = S.form == "diamond", T.form == "diamond"
        if idx not in back:
            if abs(S.y - T.y) < 1:
                pts = [port(s, "r"), port(t, "l")]
            elif sgw:
                pts = [port(s, "b" if T.y > S.y else "t"), (S.x, T.y), port(t, "l")]
            elif tgw:
                pts = [port(s, "r"), (T.x, S.y), port(t, "t" if S.y < T.y else "b")]
            else:
                mx = T.x - COLW / 2
                pts = [port(s, "r"), (mx, S.y), (mx, T.y), port(t, "l")]
        else:
            k = back_count[t]
            back_count[t] += 1
            xo = S.x + COLW / 2 - 14 - 6 * k
            off = -10 + 20 * k if k else 0
            ex = T.x + off
            skey, tkey = lane_of(s), lane_of(t)
            if skey == tkey:
                # 同じレーンの戻りは、レーンの下の余白を通す
                yy = lane_top[skey] + nsub[skey] * ROWH - 8 - 7 * k
                pts = [port(s, "b"), (S.x, yy), (ex, yy), (ex, rim_y(t, off, True))]
            elif T.y < S.y:
                yy = lane_top[tkey] + 7 + 7 * k
                pts = [port(s, "r"), (xo, S.y), (xo, yy), (ex, yy), (ex, rim_y(t, off, False))]
            else:
                yy = lane_top[tkey] + nsub[tkey] * ROWH - 8 - 7 * k
                pts = [port(s, "r"), (xo, S.y), (xo, yy), (ex, yy), (ex, rim_y(t, off, True))]
        label = None
        if f["label"]:
            segs = list(zip(pts, pts[1:]))
            if idx in back:
                (ax, ay), (bx, by) = segs[-2]
            else:
                (ax, ay), (bx, by) = max(segs, key=lambda sg: abs(sg[0][0] - sg[1][0]) + abs(sg[0][1] - sg[1][1]))
            lx, ly = (ax + bx) / 2, (ay + by) / 2
            w = tw(f["label"], 11) + 8
            if abs(ax - bx) < 1:
                label = Label(lx + 4, ly - 9, w, 16, lx + 8, ly + 3, "start")
            else:
                label = Label(lx - w / 2, ly - 20, w, 16, lx, ly - 8, "middle")
        d.edges.append(Edge(f"{s}→{t}", s, t, "seq", pts, f["conf"], f["default"], f["label"], f["row"], label))

    for f, (x, blocked) in zip(msgs, msg_x):
        name, node, inbound = split(f)
        E, N = d.shapes[name], d.shapes[node]
        yb = E.y + E.hh
        yn = N.y - N.hh
        pts = [(x, yb), (x, yn - 12), (N.x, yn - 12), (N.x, yn)] if blocked else [(x, yb), (x, yn)]
        if not inbound:
            pts.reverse()
        label = None
        if f["label"]:
            ly = yb + 22 + (rank[node] % 2) * 20
            label = Label(x + 4, ly - 12, tw(f["label"], 11) + 8, 16, x + 8, ly, "start")
        d.edges.append(Edge(f"{f['src']}→{f['dst']}", f["src"], f["dst"], "msg", pts, f["conf"], False,
                            f["label"], f["row"], label))
    return d


L1_BW, L1_BH = 230, 128           # L1 の箱
L1_PH, L1_PGAP, L1_ROWGAP = 46, 14, 40   # 相手の箱の高さ、相手どうしの間、行の間
L1_PMIN, L1_PMAX = 120, 220       # 相手の箱の幅の下限・上限
L1_MARGIN = 40


def _partner_w(text: str) -> float:
    return min(max(tw(text, 13) + 28, L1_PMIN), L1_PMAX)


def layout_l1(book: dict) -> Diagram:
    """L1 ごとに 1 行：入りの相手 → L1 → 出の相手。行どうしは線で結ばない。

    相手は行ごとに箱を作る（同じ相手でも共有しない）。相手が L1 なら参照の箱（role ref）にする。
    L1 の箱の高さを相手の段の数に合わせて伸ばすので、線はすべてまっすぐ横に引ける。
    """
    l1_names = {v["name"] for v in book["l1s"].values()}
    rows = []
    for v in book["l1s"].values():
        name = v["name"]
        ins = [r for r in book["rels"] if r["dst"] == name]
        outs = [r for r in book["rels"] if r["src"] == name]
        rows.append((name, ins, outs))

    all_ins = [r for _, ins, _ in rows for r in ins]
    all_outs = [r for _, _, outs in rows for r in outs]

    def gap(rels):
        """相手と L1 のあいだ。いちばん長いラベルが、両側に 30 ずつ空けて収まる幅。"""
        return max(tw(r["label"], 11) + 10 for r in rels) + 60 if rels else 0

    in_right = L1_MARGIN + max((_partner_w(r["src"]) for r in all_ins), default=0)
    box_left = in_right + gap(all_ins)
    box_right = box_left + L1_BW
    out_left = box_right + gap(all_outs)
    out_w = max((_partner_w(r["dst"]) for r in all_outs), default=0)

    d = Diagram(name="L1")
    d.width = out_left + out_w + L1_MARGIN
    y = L1_MARGIN
    for name, ins, outs in rows:
        k = max(len(ins), len(outs), 1)
        h = max(L1_BH, k * L1_PH + (k - 1) * L1_PGAP)
        d.shapes[name] = Shape(name, "rect", "l1", box_left + L1_BW / 2, y + h / 2, L1_BW / 2, h / 2)
        for side, rels in (("入り", ins), ("出", outs)):
            top = y + (h - len(rels) * L1_PH - (len(rels) - 1) * L1_PGAP) / 2
            for j, r in enumerate(rels):
                other = r["src"] if side == "入り" else r["dst"]
                w = _partner_w(other)
                cx = in_right - w / 2 if side == "入り" else out_left + w / 2
                cy = top + j * (L1_PH + L1_PGAP) + L1_PH / 2
                sid = f"{name}の{side}{j + 1}：{other}"
                d.shapes[sid] = Shape(sid, "rect", "ref" if other in l1_names else "outside",
                                      cx, cy, w / 2, L1_PH / 2, other)
                src, dst = (sid, name) if side == "入り" else (name, sid)
                x1, x2 = (in_right, box_left) if side == "入り" else (box_right, out_left)
                lw = tw(r["label"], 11) + 10
                lx = (x1 + x2) / 2
                d.edges.append(Edge(f"{r['src']}→{r['dst']}", src, dst, "rel", [(x1, cy), (x2, cy)],
                                    r["conf"], False, r["label"], r["row"],
                                    Label(lx - lw / 2, cy - 9, lw, 18, lx, cy + 4, "middle")))
        y += h + L1_ROWGAP
    d.height = y - L1_ROWGAP + L1_MARGIN
    return d
