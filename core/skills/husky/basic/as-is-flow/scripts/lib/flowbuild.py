# -*- coding: utf-8 -*-
"""`<src>/flows/*.toml`（座標なしの宣言）から図を組む。

    flows/*.toml  →  Graph  →  Layout（座標）  →  class D（SVG）

BPMN のプロセス図（②連携図・③業務フロー図）はすべてこの経路を通る。
描画は `class D` が担うので、不変則の機械検査（Pool を跨ぐ Sequence Flow、
重なり、貫通、ラベル隠れ）は宣言から組んだ図にもそのまま効く。
"""

import tomllib

import paths
from layout import Graph, Layout, lines_of
from render import D

FLOWS = paths.src("flows")

# 宣言で定義された図。ここに無い図は figures.py が座標を持つ（凡例・ツリー）
MIGRATED = tuple(sorted(p.stem for p in FLOWS.glob("*.toml")))

_EVENT = ("start", "mid", "end")


def load(fid):
    with open(FLOWS / f"{fid}.toml", "rb") as fp:
        return tomllib.load(fp)


def build(fid):
    """1 枚の図を組む。返り値は `figures.py` の `fig_*` と同じ `D`。"""
    spec = load(fid)
    g = Graph(spec)
    L = Layout(g)
    d = D(L.w, L.h, fid)

    # ---- 器（Pool / Lane）------------------------------------------
    for p in g.pools:
        b = L.pool_box[p["id"]]
        if p.get("blackbox"):
            d.blackbox(p["id"], b["x"], b["y"], b["w"], b["h"], p["label"])
            continue
        lanes = [(lab, L.lanes[(p["id"], lab)]["h"]) for lab in p["lanes"]]
        d.pool(p["id"], b["x"], b["y"], b["w"], lanes, p["label"])

    # ---- ノード（宣言順に描く）--------------------------------------
    for i in g.order:
        n = g.nodes[i]
        v = L.place[i]
        k = n["kind"]
        # Data Store / Data Object は Pool の外に置く（参加者ではない）
        pool = _pool_id(g, n) if n.get("lane") else None
        tone = n.get("tone", "norm")
        gap = n.get("gap")
        if k in _EVENT:
            d.ev(i, v["cx"], v["cy"], pool, k, n.get("event"),
                 n.get("label"), tone, gap, r=v["w"] / 2.0)
        elif k in ("xor", "and"):
            d.gate(i, v["cx"], v["cy"], pool, k, n.get("label"), r=v["w"] / 2.0)
        elif k == "task":
            d.task(i, v["cx"], v["cy"], lines_of(n.get("label")), pool,
                   n.get("task", "user"), tone, gap, v["w"], v["h"],
                   n.get("proc"))
        elif k == "call":
            d.call(i, v["cx"], v["cy"], lines_of(n.get("label")), pool,
                   n["l2"], tone, gap, v["w"], v["h"], n.get("proc"))
        elif k == "store":
            d.store(i, v["cx"], v["cy"], lines_of(n.get("label")), tone,
                    v["w"], v["h"], gap)
        elif k == "dobj":
            d.dobj(i, v["cx"], v["cy"], lines_of(n.get("label")), tone,
                   v["w"], v["h"], gap)
        else:
            raise SystemExit(f"[{fid}] 未知の kind: {k}")

    # ---- フロー -----------------------------------------------------
    for f in g.flows:
        sa, sb, mid, oa, ob = L.route(f)
        d.flow(f["from"], f["to"], sa, sb, f.get("kind", "seq"), f.get("label"),
               mid or None, oa, ob, f.get("default", False),
               f.get("tone", "norm"), f.get("gap"))

    # ---- 注記 -------------------------------------------------------
    for n in g.notes:
        v = L.place[n["id"]]
        d.note(n["id"], v["cx"], v["cy"], lines_of(n["text"]), n.get("attach"),
               n.get("tone", "norm"), v["w"], v["h"], n.get("aside", "top"))

    d.name = spec["name"]          # SVG の <title>（読み上げと図の名前）
    return d


def _pool_id(g, n):
    for p in g.pools:
        if not p.get("blackbox") and n.get("lane", "") in p.get("lanes", [""]):
            return p["id"]
    raise SystemExit(f"[layout] Lane が Pool に無い: {n.get('lane')!r}")
