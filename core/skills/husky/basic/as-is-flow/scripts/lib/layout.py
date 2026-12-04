# -*- coding: utf-8 -*-
"""配置（Layer 2）。宣言的なグラフ → 座標。

`<src>/flows/*.toml` は座標を 1 つも持たない。この層が

  - Lane から y を、Sequence Flow の位相順から x を決め
  - 箱の寸法をラベルの行数と `src/tokens.toml` のタイポ値から算出し
  - フローの経路を溝（列と列・行と行のあいだ）に通す

**この層は色を知らない。** 業務の意味も知らない——受け取るのはグラフだけ。

手置きの図が持っていた構造をそのまま規則にしている：

    [注記バンド]        pool の上。attach 先の真上に置き、引き出し線で結ぶ
    [Pool：Lane]        Lane ごとに 主行（spine）＋ 分岐行
    [Black Box Pool]    pool の下
    [Data Store バンド]  pool の下。参照元の列に合わせる

外部エンジン（Graphviz / ELK / dagre）を使わないのは、記法を限定集合に絞って
あるから（BPMN 2.0 の限定集合しか使わない）。Lane が y を、位相順が x を決めるので
汎用の Sugiyama は要らない。これは記法を絞った設計判断の配当である。

逃げ道は**ヒントだけ**。絶対座標は受け取らない（許した瞬間に、図の途中へ
1 個入れると以降の全座標を直す状態に戻る）。
  node.pin  = "same-col"  直前のノードと同じ列に置く（Lane 間の受け渡し）
  node.row  = 整数        行を明示する
  node.order= 整数        同じ位置の並び順
  note.aside= top/left/right/bottom   注記を出す向き
"""

import tokens

M = tokens.METRIC
S = tokens.SPACE
B = tokens.BOX

# 1 つの Sequence Flow の始点・終点として扱うノード（Pool は含まない）
FLOWABLE = ("start", "mid", "end", "task", "call", "xor", "and")
EVENTS = ("start", "mid", "end")
GATES = ("xor", "and")


# =====================================================================
#  文字寸法
# =====================================================================

text_w = tokens.text_w              # 文字列の幅の見積り（render と同じものを使う）


def lines_of(label):
    """ラベルを行に割る。文字列の "\\n" も行の区切りとして扱う。

    ここで割らないと、`_outside_h` が 2 行のイベント名に 1 行分しか場所を
    空けず、下の行が次の行のノードに重なる（render は割って描くため）。
    """
    if label is None:
        return []
    return label.split("\n") if isinstance(label, str) else list(label)


def _label_box(label, cls, min_w, min_h, pad_x=None, pad_y=None):
    """ラベルの行から箱の寸法を出す。手書きの w=/h= を置き換えるもの。"""
    ls = lines_of(label)
    fs = tokens.size(cls)
    lh = tokens.line_height(cls)
    pad_x = M["label_pad_x"] if pad_x is None else pad_x
    pad_y = M["label_pad_y"] if pad_y is None else pad_y
    w = max([min_w] + [text_w(l, fs) + pad_x for l in ls])
    h = max(min_h, len(ls) * lh + pad_y)
    return round(w), round(h)


def size_of(n):
    """ノードの外形。種別ごとの既定寸法とラベルから決まる。"""
    k = n["kind"]
    if k in GATES:
        return 2 * B["gate_r"], 2 * B["gate_r"]
    if k in EVENTS:
        return 2 * B["event_r"], 2 * B["event_r"]
    if k == "call":
        return _label_box(n.get("label"), "tasklab", B["call_w"], B["call_h"])
    if k == "task":
        return _label_box(n.get("label"), "tasklab", B["task_w"], B["task_h"])
    if k == "store":
        return _label_box(n.get("label"), "storelab", B["store_w"], B["store_h"])
    if k == "dobj":
        return _label_box(n.get("label"), "storelab", B["dobj_w"], B["dobj_h"])
    raise SystemExit(f"[layout] 未知の kind: {k}")


def _outside_w(n, node_w):
    """図形の外に出るラベルが左右に張り出す量（片側, px）。

    イベント名は円の下・ゲートウェイ名は菱形の上に置く。ラベルは図形より
    広くなりうるので、外形（`_extent`）と列幅がこれを見ないと、右端の
    ラベルが viewBox の外に出て**静かに切れる**（サイズを上げると起きる）。
    """
    ls = lines_of(n.get("label"))
    if not ls or n["kind"] not in EVENTS + GATES:
        return 0.0
    fs = tokens.size("evlab")
    wide = max(text_w(l, fs) for l in ls)
    return max(0.0, (wide - node_w) / 2.0)


def _outside_h(n):
    """ノードの外に出るラベルが要求する上下の余白（上, 下）。"""
    ls = lines_of(n.get("label"))
    if not ls:
        return 0, 0
    lh = tokens.line_height("evlab")
    if n["kind"] in EVENTS:                       # ラベルは円の下
        return 0, M["ev_label_gap"] + len(ls) * lh
    if n["kind"] in GATES:                        # ラベルは菱形の上
        return M["gate_label_gap"] + len(ls) * lh, 0
    return 0, 0


# =====================================================================
#  グラフ
# =====================================================================

class Graph:
    """flows/*.toml をそのまま持つ、座標を持たないグラフ。"""

    def __init__(self, spec):
        self.spec = spec
        self.pools = spec.get("pools", [])
        self.nodes = {n["id"]: dict(n) for n in spec.get("nodes", [])}
        self.order = [n["id"] for n in spec.get("nodes", [])]
        self.flows = [dict(f) for f in spec.get("flows", [])]
        self.notes = [dict(x) for x in spec.get("notes", [])]
        for i, n in enumerate(self.notes):
            n.setdefault("id", f"_n{i+1}")
        self._check()

    def _check(self):
        if not self.spec.get("name"):
            raise SystemExit("[layout] 宣言に name（図の名前）が無い")
        for f in self.flows:
            for k in ("from", "to"):
                if f[k] not in self.nodes and not self._is_pool(f[k]):
                    raise SystemExit(f"[layout] フローが未定義のノードを指す: {f[k]}")
        for n in self.notes:
            # attach の無い注記は「図全体への注記」。引き出し線を持たず末尾に置く
            if n.get("attach") is not None and n["attach"] not in self.nodes:
                raise SystemExit(f"[layout] 注記が未定義のノードに付く: {n['attach']}")
        for n in self.nodes.values():
            for key in n:
                if key in ("x", "y", "cx", "cy", "w", "h"):
                    raise SystemExit(
                        f"[layout] flows の宣言に座標を書いてはいけない: "
                        f"{n['id']}.{key}（位置はヒントで表す）")

    def _is_pool(self, i):
        return any(p["id"] == i for p in self.pools)

    def pool_of(self, i):
        return next((p for p in self.pools if p["id"] == i), None)

    def seq(self):
        return [f for f in self.flows if f.get("kind", "seq") == "seq"
                and f["from"] in self.nodes and f["to"] in self.nodes]

    def succ(self, i, kind="seq"):
        return [f["to"] for f in self.flows
                if f["from"] == i and f.get("kind", "seq") == kind]

    def pred(self, i, kind="seq"):
        return [f["from"] for f in self.flows
                if f["to"] == i and f.get("kind", "seq") == kind]


# =====================================================================
#  列（x 軸）：Sequence Flow の位相順
# =====================================================================

def _back_edges(g):
    """後退辺（差し戻し・ループ）。層別化から除く。"""
    edges = [(f["from"], f["to"]) for f in g.seq()]
    adj = {}
    for a, b in edges:
        adj.setdefault(a, []).append(b)
    back, state = set(), {}

    def walk(u):
        state[u] = 1
        for v in adj.get(u, []):
            if state.get(v) == 1:
                back.add((u, v))
            elif state.get(v) is None:
                walk(v)
        state[u] = 2

    for i in g.order:
        if i in g.nodes and state.get(i) is None and g.nodes[i]["kind"] in FLOWABLE:
            walk(i)
    return back


def columns(g):
    """列番号。最長経路で層別化するので、分岐は合流点で列が揃う。"""
    back = _back_edges(g)
    edges = [(f["from"], f["to"]) for f in g.seq() if (f["from"], f["to"]) not in back]
    ins = {i: [] for i in g.nodes}
    for a, b in edges:
        ins[b].append(a)
    col, guard = {}, 0
    todo = [i for i in g.order if g.nodes[i]["kind"] in FLOWABLE]
    while todo:
        guard += 1
        if guard > 10000:
            raise SystemExit("[layout] 列の決定が収束しない（循環の疑い）")
        i = todo.pop(0)
        ps = ins[i]
        if any(p not in col for p in ps):
            todo.append(i)
            continue
        if not ps:
            col[i] = 0
            continue
        # Lane を跨ぐ受け渡しは列を進めない（pin="same-col" のヒント）
        same = g.nodes[i].get("pin") == "same-col"
        col[i] = max(col[p] + (0 if same else 1) for p in ps)
    return col


# =====================================================================
#  行（y 軸）：Lane と、その中の主行 / 分岐行
# =====================================================================

def _reach(g, i, back):
    """i から Sequence Flow で到達できるノード（後退辺は辿らない）。"""
    seen, stack = set(), [i]
    while stack:
        u = stack.pop()
        for f in g.flows:
            if f["from"] != u or f.get("kind", "seq") != "seq":
                continue
            v = f["to"]
            if v in seen or (u, v) in back or v not in g.nodes:
                continue
            seen.add(v)
            stack.append(v)
    return seen


def rows(g, col):
    """行番号。0 が主行。手置きの図が守っていた 3 つの型をそのまま規則にした。

      1. **合流点へ直行する辺がある**（迂回する枝がある）
         → 直行する辺を主行に残し、迂回する枝を 1 行下に落とす（f-review）
      2. **2 本の枝が同じ合流点で合流し、どちらにも中間ノードがある**
         → 主行の上下に対称に開く。`default` の枝を下にする（f-visit / f-input / f-pipe）
      3. **片方が行き止まり**（早期終了など）
         → 到達ノードの多い枝を主行に残し、もう一方を下に落とす（f-prep）

    ここで付けるのは符号つきの相対値（-1 / 0 / +1）で、最後に Lane ごとに
    0 から始まる連番へ詰め直す。
    """
    back = _back_edges(g)
    row = {i: 0 for i in g.nodes if g.nodes[i]["kind"] in FLOWABLE}
    for i in g.order:
        if i not in row:
            continue
        fwd = [f for f in g.flows
               if f["from"] == i and f.get("kind", "seq") == "seq"
               and f["to"] in g.nodes and (i, f["to"]) not in back]
        if len(fwd) < 2:
            continue
        outs = [f["to"] for f in fwd]
        reach = {o: _reach(g, o, back) for o in outs}

        # 型 1：合流点へ直行する辺
        straight = next((o for o in outs
                         if any(o in reach[p] for p in outs if p != o)), None)
        if straight is None and len(outs) == 2:
            shared = reach[outs[0]] & reach[outs[1]]
            if shared:                                   # 型 2：対称に開く
                dflt = next((f["to"] for f in fwd if f.get("default")), outs[1])
                other = next(o for o in outs if o != dflt)
                for o, d in ((other, -1), (dflt, +1)):
                    for v in ({o} | reach[o]) - shared:
                        row[v] = row[i] + d
                continue
        if straight is None:                             # 型 3：本流を直線に
            straight = max(outs, key=lambda o: (len(reach[o]), -col[o]))
        keep = {straight} | reach[straight]
        for o in outs:
            if o == straight:
                continue
            for v in ({o} | reach[o]) - keep:
                row[v] = row[i] + 1

    for i, n in g.nodes.items():                          # ヒントで明示された行
        if "row" in n:
            row[i] = n["row"]

    # Lane ごとに 0 から始まる連番へ詰め直す
    out = {}
    lanes = {}
    for i in row:
        lanes.setdefault(g.nodes[i].get("lane", ""), []).append(i)
    for ids in lanes.values():
        steps = sorted({row[i] for i in ids})
        rank = {v: k for k, v in enumerate(steps)}
        for i in ids:
            out[i] = rank[row[i]]
    return out


# =====================================================================
#  レイアウト本体
# =====================================================================

class Layout:
    """算出済みの座標。`place[i] = dict(cx, cy, w, h)`。"""

    def __init__(self, g):
        self.g = g
        self.place = {}
        self.lanes = {}          # (pool_id, lane 名) → dict(y, h, cy_of_row)
        self.pool_box = {}       # pool_id → dict(x, y, w, h)
        self.w = self.h = 0
        self._run()

    # ---- 1. 骨格 ---------------------------------------------------
    def _run(self):
        g = self.g
        self.back = _back_edges(g)
        self.col = columns(g)
        self.row = rows(g, self.col)
        self.size = {i: size_of(n) for i, n in g.nodes.items()
                     if n["kind"] in FLOWABLE + ("store", "dobj")}
        self._columns_x()
        self._lanes_y()
        self._place_flowable()
        self._place_stores()
        self._place_blackbox()
        self._place_notes()
        self._extent()

    # ---- 2. 列の x -------------------------------------------------
    def _columns_x(self):
        widths = {}
        for i, c in self.col.items():
            w = self.size[i][0]
            w += 2 * _outside_w(self.g.nodes[i], w)   # 円より広いイベント名の張り出し
            widths[c] = max(widths.get(c, 0), w)
        self._widen_for_corner_labels(widths)
        gaps = self._gaps(widths)
        x = S["margin"] + B["pool_band_w"] + B["lane_band_w"] + S["col_gap"]
        self.colx, self.colw, self.colgap = {}, widths, gaps
        for c in sorted(widths):
            self.colx[c] = x + widths[c] / 2.0
            x += widths[c] + gaps[c]
        self.body_right = x - gaps[max(widths)] + S["col_gap"] / 2

    def _plate_w(self, label):
        """フローの条件ラベルの下敷きの幅。render の `_flowlab` と同じ見積り。"""
        fs = tokens.size("flowlab")
        return (max(text_w(x, fs) for x in str(label).split("\n"))
                + M["flowlab_pad_x"])

    def _labelled_seq(self):
        """条件ラベルを持ち、隣り合う列を結ぶ Sequence Flow。"""
        for f in self.g.seq():
            a, b = f["from"], f["to"]
            if not f.get("label") or a not in self.col or b not in self.col:
                continue
            if abs(self.col[a] - self.col[b]) != 1:
                continue
            yield f, a, b

    def _widen_for_corner_labels(self, widths):
        """行を跨ぐ経路のラベルが収まるまで**列**を広げる。

        行を跨ぐ経路は「折れ角」に条件ラベルを置く（`route` の中間点。下の行へ
        なら出発側の列の中心、上の行へ戻るなら到着側の列の中心）。下敷きは
        その列の中心に左右対称に載るので、列がその幅を持っていれば隣の箱に
        届かない——溝の側で受けると左右のどちらに逃がすかを決める話になる。
        """
        for f, a, b in self._labelled_seq():
            if self.row.get(a) == self.row.get(b):
                continue
            # 下の行へ：折れ角は a の列。上の行へ戻る：折れ角は b の列
            c = self.col[a] if self.place_below(a, b) else self.col[b]
            widths[c] = max(widths[c], self._plate_w(f["label"]))

    def place_below(self, a, b):
        """b が a より下の行か（`route` の分岐と同じ判定）。"""
        return self.row.get(b, 0) > self.row.get(a, 0)

    def _gaps(self, widths):
        """列と列のあいだの溝。横に走るフローのラベルが収まるまで広げる。

        溝が狭いとラベルが隣の箱に乗る——`check_layout` が拾う失敗なので、
        ここで先に幅を確保しておく。行を跨ぐ経路のラベルは溝ではなく列で
        受ける（`_widen_for_corner_labels`）。
        """
        gaps = {c: S["col_gap"] for c in widths}
        for f, a, b in self._labelled_seq():
            if self.row.get(a) != self.row.get(b):
                continue                       # 縦に折れる経路のラベルは溝を跨がない
            lo = min(self.col[a], self.col[b])
            need = self._plate_w(f["label"]) + S["col_gap"] / 2
            gaps[lo] = max(gaps[lo], round(need))
        return gaps

    def gutter_x(self, c, side=1):
        """列 c の左右の溝の中心。フローの縦の折れ線が通る場所。"""
        if side > 0:
            return self.colx[c] + self.colw[c] / 2.0 + self.colgap[c] / 2.0
        prev = max([k for k in self.colx if k < c], default=None)
        if prev is None:
            return self.colx[c] - self.colw[c] / 2.0 - S["col_gap"] / 2.0
        return (self.colx[prev] + self.colw[prev] / 2.0
                + self.colgap[prev] / 2.0)

    # ---- 3. Lane の y ----------------------------------------------
    def _lanes_y(self):
        g = self.g
        y = S["margin"] + self._notes_band_h() + S["band_gap"]
        # 上に置く Black Box Pool（顧客など、自 Pool の外側の参加者）
        self.bb_above = [p for p in g.pools
                         if p.get("blackbox") and p.get("side") == "above"]
        for p in self.bb_above:
            self.pool_box[p["id"]] = dict(x=S["margin"], y=round(y), w=0,
                                          h=B["call_h"])
            y += B["call_h"] + S["pool_gap"]
        first = True
        for p in g.pools:
            if p.get("blackbox"):
                continue
            if not first:
                y += S["pool_gap"]
            first = False
            top = y
            for lane in p.get("lanes", [""]):
                ids = [i for i, n in g.nodes.items()
                       if n.get("lane") == lane and i in self.row]
                nrows = max([self.row[i] for i in ids], default=0) + 1
                cy, yy = {}, y + S["lane_pad"]
                for r in range(nrows):
                    rid = [i for i in ids if self.row[i] == r]
                    up = max([_outside_h(g.nodes[i])[0] for i in rid], default=0)
                    dn = max([_outside_h(g.nodes[i])[1] for i in rid], default=0)
                    hh = max([self.size[i][1] for i in rid], default=0)
                    yy += up
                    cy[r] = yy + hh / 2.0
                    yy += hh + dn + (S["row_gap"] if r + 1 < nrows else 0)
                # 差し戻し（後退辺）が逆走するための通り道を Lane の下端に空ける。
                # Lane の中を横切って戻すと途中のノードを貫くため（手置きの図も
                # 同じ場所を使っていた）。
                need_back = any(g.nodes[a].get("lane") == lane
                                for a, _b in self.back if a in g.nodes)
                extra = S["back_gap"] if need_back else 0
                lane_h = round(yy - y + S["lane_pad"] + extra)
                self.lanes[(p["id"], lane)] = dict(
                    y=y, h=lane_h, cy=cy,
                    corridor=(y + lane_h - S["back_gap"] / 2.0
                              if need_back else None))
                y += lane_h
            self.pool_box[p["id"]] = dict(
                x=S["margin"], y=top, w=round(self.body_right - S["margin"]),
                h=round(y - top))
        self.pool_bottom = y

    def _notes_band_h(self):
        hs = [_label_box(n["text"], "annolab", 0, 0,
                         M["note_pad_x"], M["note_pad_y"])[1]
              for n in self.g.notes
              if n.get("attach") is not None and n.get("aside", "top") == "top"]
        return max(hs, default=0)

    # ---- 4. ノードを置く -------------------------------------------
    def _place_flowable(self):
        for i, n in self.g.nodes.items():
            if n["kind"] not in FLOWABLE:
                continue
            lane = self.lanes[(self._pool_of_node(n), n.get("lane", ""))]
            w, h = self.size[i]
            self.place[i] = dict(cx=round(self.colx[self.col[i]], 1),
                                 cy=round(lane["cy"][self.row[i]], 1), w=w, h=h)

    def _pool_of_node(self, n):
        for p in self.g.pools:
            if p.get("blackbox"):
                continue
            if n.get("lane", "") in p.get("lanes", [""]):
                return p["id"]
        raise SystemExit(f"[layout] Lane が Pool に無い: {n.get('lane')!r}")

    # ---- 5. Data Store バンド --------------------------------------
    def _place_stores(self):
        g = self.g
        ids = [i for i in g.order if g.nodes[i]["kind"] in ("store", "dobj")]
        if not ids:
            self.store_bottom = self.pool_bottom
            return
        y = self.pool_bottom + S["band_gap"]
        h = max(self.size[i][1] for i in ids)
        cursor = 0.0
        for i in ids:
            w = self.size[i][0]
            # 参照元の列に合わせ、重なるなら右へ送る
            partners = [x for x in g.succ(i, "data") + g.pred(i, "data")
                        if x in self.place]
            want = (min(self.place[p]["cx"] for p in partners) if partners
                    else self.colx[min(self.colx)])
            cx = max(want, cursor + w / 2.0) if cursor else want
            cx = max(cx, S["margin"] + B["pool_band_w"] + w / 2.0)
            self.place[i] = dict(cx=round(cx, 1), cy=round(y + h / 2.0, 1),
                                 w=w, h=self.size[i][1])
            cursor = cx + w / 2.0 + S["store_gap"]
        self.store_bottom = y + h

    # ---- 6. Black Box Pool -----------------------------------------
    def _place_blackbox(self):
        """Black Box Pool。`full=true` なら本体と同じ幅、無ければ交信相手の側だけ。"""
        g = self.g
        for p in self.bb_above:                       # 上に置いたものの幅を決める
            b = self.pool_box[p["id"]]
            b["x"], b["w"] = self._bb_span(p)
        below = [p for p in g.pools
                 if p.get("blackbox") and p.get("side") != "above"]
        # Data Store バンドの下から始める（store が無ければ store_bottom ==
        # pool_bottom）。below が無いときに store_bottom を見ないのは、y が
        # bb_bottom（注記の足場）として残り、store 持ちの図の出力を動かすため
        y = (max(self.pool_bottom, self.store_bottom) if below
             else self.pool_bottom) + S["band_gap"]
        for p in below:
            x, w = self._bb_span(p)
            h = B["call_h"]
            self.pool_box[p["id"]] = dict(x=x, y=round(y), w=w, h=h)
            y += h + S["pool_gap"]
        self.bb_bottom = y

    def _bb_span(self, p):
        """Black Box Pool の左端と幅。"""
        if p.get("full"):
            return S["margin"], round(self.body_right - S["margin"])
        xs = [self.place[x]["cx"] for x in
              self.g.succ(p["id"], "msg") + self.g.pred(p["id"], "msg")
              if x in self.place]
        left = round(min(xs) - B["task_w"] if xs
                     else S["margin"] + B["pool_band_w"])
        left = max(left, S["margin"])
        return left, round(max(self.body_right - left, 3 * B["task_w"]))

    # ---- 7. 注記バンド ---------------------------------------------
    def _place_notes(self):
        used = []
        foot = max(self.pool_bottom, self.store_bottom, self.bb_bottom)
        # attach 先の x 順に置く。引き出し線が交差しないようにするため
        ordered = sorted(self.g.notes,
                         key=lambda n: (n.get("attach") is None,
                                        n.get("order", 0),
                                        self.place[n["attach"]]["cx"]
                                        if n.get("attach") else 0))
        for n in ordered:
            w, h = _label_box(n["text"], "annolab", 0, 0,
                              M["note_pad_x"], M["note_pad_y"])
            if n.get("attach") is None:               # 図全体への注記
                cx = (S["margin"] + self.body_right) / 2.0
                self.place[n["id"]] = dict(cx=round(cx, 1),
                                           cy=round(foot + S["band_gap"] / 2 + h / 2, 1),
                                           w=round(w), h=round(h))
                foot += S["band_gap"] / 2 + h
                continue
            t = self.place[n["attach"]]
            aside = n.get("aside", "top")
            if aside == "top":
                cx = max(t["cx"], S["margin"] + w / 2.0)
                cy = S["margin"] + self._notes_band_h() / 2.0
                # 引き出し線が途中のノードを貫くならさらに横へ逃がす
                # （attach 先が主行より下にあると、真上のノードに当たる）。
                # 逃がす向きは**右だけ**にする：注記は attach 先の x 順に置くので
                # 左へ戻すと、すでに置いた注記の上に乗る（解いた重なりが復活する）
                anchor = (t["cx"], t["cy"] - t["h"] / 2.0)
                for _k in range(24):
                    moved = False
                    for ux, uw in used:                   # 左右の重なりを解く
                        if abs(cx - ux) < (w + uw) / 2.0 + S["note_gap"]:
                            cx = ux + (uw + w) / 2.0 + S["note_gap"]
                            moved = True
                    if moved:
                        continue                          # 動いたら両方を再判定
                    if not self._seg_blocked((cx, cy + h / 2.0), anchor,
                                             {n["attach"], n["id"]}):
                        break
                    cx += S["col_gap"] + w / 4.0
                used.append((cx, w))
            elif aside == "left":
                # Lane の左端の空きに寄せる。attach 先の手前のフローと
                # 重ならないようにするため、隣に置かない
                cx = S["margin"] + B["pool_band_w"] + B["lane_band_w"] + w / 2.0
                cy = t["cy"]
            elif aside == "right":
                cx = t["cx"] + t["w"] / 2.0 + w / 2.0 + S["col_gap"]
                cy = t["cy"]
            else:
                cx, cy = t["cx"], t["cy"] + t["h"] / 2.0 + h / 2.0 + S["row_gap"]
            self.place[n["id"]] = dict(cx=round(cx, 1), cy=round(cy, 1),
                                       w=round(w), h=round(h))

    # ---- 8. 図の外形 -----------------------------------------------
    def _extent(self):
        xs = [v["cx"] + v["w"] / 2.0 for v in self.place.values()]
        ys = [v["cy"] + v["h"] / 2.0 for v in self.place.values()]
        for b in self.pool_box.values():
            xs.append(b["x"] + b["w"])
            ys.append(b["y"] + b["h"])
        for i, n in self.g.nodes.items():
            if i in self.place:
                v = self.place[i]
                ys.append(v["cy"] + v["h"] / 2.0 + _outside_h(n)[1])
                xs.append(v["cx"] + v["w"] / 2.0 + _outside_w(n, v["w"]))
        self.w = round(max(xs) + S["margin"])
        self.h = round(max(ys) + S["margin"])

    # ---- 9. 経路 ---------------------------------------------------
    def _seg_blocked(self, p, q, skip):
        """線分 p-q が他のノードの矩形を貫くか（引き出し線の検査用）。"""
        for i, v in self.place.items():
            if i in skip:
                continue
            x0, x1 = v["cx"] - v["w"] / 2.0, v["cx"] + v["w"] / 2.0
            y0, y1 = v["cy"] - v["h"] / 2.0, v["cy"] + v["h"] / 2.0
            if _seg_rect(p, q, (x0, y0, x1, y1)):
                return True
        return False

    def _blocked(self, x, y0, y1, skip):
        """縦線 (x, y0)-(x, y1) が他のノードを貫くか。"""
        y0, y1 = min(y0, y1), max(y0, y1)
        for i, v in self.place.items():
            if i in skip:
                continue
            if abs(v["cx"] - x) >= v["w"] / 2.0:
                continue
            if v["cy"] + v["h"] / 2.0 > y0 and v["cy"] - v["h"] / 2.0 < y1:
                return True
        return False

    @property
    def band_gutter_y(self):
        """Pool と Data Store バンドのあいだの溝。データフローが横に走る高さ。"""
        hs = [self.size[i][1] for i, n in self.g.nodes.items()
              if n["kind"] in ("store", "dobj")]
        top = self.store_bottom - max(hs) if hs else self.store_bottom
        return (self.pool_bottom + top) / 2.0

    def _route_data(self, a, b):
        """Data Association の経路。

        Data Store バンドは Pool の下にあるので、経路は必ず
        「箱の下の辺 ↔ 帯のあいだの溝 ↔ Store の上の辺」を通る。
        溝から箱へまっすぐ上がれないときは
          ① 箱の幅の中で、他のノードを避ける x を探す
          ② それでも無ければ、列の溝を使って箱の横から入る
        """
        gy = self.band_gutter_y
        av, bv = self.place[a], self.place[b]
        # up=True … Store（a）から箱（b）へ上げる／False … 箱（a）から Store（b）へ
        up = av["cy"] > bv["cy"]
        node, store = (b, a) if up else (a, b)
        nv, sv = self.place[node], self.place[store]
        skip = {a, b}
        bottom = nv["cy"] + nv["h"] / 2.0             # 箱の、帯に面した辺
        for off in (0.0, 60.0, -60.0, 80.0, -80.0, 40.0, -40.0):
            if abs(off) > nv["w"] / 2.0 - 12:
                continue
            if self._blocked(nv["cx"] + off, gy, bottom, skip):
                continue
            if up:
                return "top", "bottom", [(sv["cx"], gy), (nv["cx"] + off, gy)], \
                    0.0, off
            return "bottom", "top", [(nv["cx"] + off, gy), (sv["cx"], gy)], \
                off, 0.0
        for side in (-1, 1):                          # 列の溝から横に入る
            gx = self.gutter_x(self.col.get(node, 0), side)
            if self._blocked(gx, gy, nv["cy"], skip):
                continue
            enter = "left" if side < 0 else "right"
            if up:
                return "top", enter, [(sv["cx"], gy), (gx, gy), (gx, nv["cy"])], \
                    0.0, 0.0
            return enter, "top", [(gx, nv["cy"]), (gx, gy), (sv["cx"], gy)], \
                0.0, 0.0
        return (("top", "bottom", [], 0.0, 0.0) if up
                else ("bottom", "top", [], 0.0, 0.0))

    def _route_msg(self, a, b):
        """Message Flow。Pool の縁は長いので、相手ノードの真下（真上）に着ける。

        往復の 2 本は左右に離して重ねない。
        """
        node = a if a in self.place else b
        pool = b if node == a else a
        pa = self.place.get(a) or self.pool_box[a]
        ay = pa["cy"] if "cy" in pa else pa["y"] + pa["h"] / 2.0
        pb = self.place.get(b) or self.pool_box[b]
        by = pb["cy"] if "cy" in pb else pb["y"] + pb["h"] / 2.0
        sides = ("bottom", "top") if ay < by else ("top", "bottom")
        if pool not in self.pool_box or node not in self.place:
            return sides[0], sides[1], [], 0.0, 0.0
        sep = S["msg_sep"] * (-1 if node == a else 1)
        pbx = self.pool_box[pool]
        off = self.place[node]["cx"] + sep - (pbx["x"] + pbx["w"] / 2.0)
        oa, ob = (sep, off) if node == a else (off, sep)
        return sides[0], sides[1], [], oa, ob

    def route(self, f):
        """1 本のフローの（始点面, 終点面, 中間点, 始点ずれ, 終点ずれ）。

        溝（列と列・行と行・帯と帯のあいだ）を通すので、格子の構成から
        交差が起きない。手置きの図が使っていた向きをそのまま規則にしている。
          下の行へ行く   … 下から出て、行の高さまで降り、左から入る
          上の行へ戻る   … 右から出て、相手の列まで進み、下から入る
        """
        a, b = f["from"], f["to"]
        kind = f.get("kind", "seq")
        if kind == "msg":
            return self._route_msg(a, b)
        if kind == "data":
            return self._route_data(a, b)
        pa, pb = self.place[a], self.place[b]
        ax, ay, bx, by = pa["cx"], pa["cy"], pb["cx"], pb["cy"]
        if (a, b) in self.back:                  # 差し戻し：Lane 下端の通り道で戻す
            lane = self.g.nodes[a].get("lane", "")
            pool = self._pool_of_node(self.g.nodes[a])
            cy = self.lanes[(pool, lane)]["corridor"]
            if cy is not None:
                off = 0.0
                for cand in (0.0, -60.0, 60.0):
                    if abs(cand) <= pb["w"] / 2.0 - 12 and not self._blocked(
                            bx + cand, cy, by + pb["h"] / 2.0, {a, b}):
                        off = cand
                        break
                return ("bottom", "bottom", [(ax, cy), (bx + off, cy)],
                        0.0, off)
        if abs(ay - by) < 1.0:                   # 同じ行：横に直進
            s = ("right", "left") if ax < bx else ("left", "right")
            return s[0], s[1], [], 0.0, 0.0
        if abs(ax - bx) < 1.0:                   # 同じ列：縦に直進（Lane の受け渡し）
            s = ("bottom", "top") if by > ay else ("top", "bottom")
            return s[0], s[1], [], 0.0, 0.0
        if by > ay:                              # 下の行へ
            return ("bottom", "left" if bx > ax else "right",
                    [(ax, by)], 0.0, 0.0)
        return ("right" if bx > ax else "left", "bottom",
                [(bx, ay)], 0.0, 0.0)


def _seg_rect(a, b, r):
    """線分 a-b が矩形 r=(x0,y0,x1,y1) と交わるか（Liang-Barsky）。"""
    x0, y0, x1, y1 = r
    px, py = a
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, px - x0), (dx, x1 - px), (-dy, py - y0), (dy, y1 - py)):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            if t > t1:
                return False
            t0 = max(t0, t)
        else:
            if t < t0:
                return False
            t1 = min(t1, t)
    return t0 <= t1
