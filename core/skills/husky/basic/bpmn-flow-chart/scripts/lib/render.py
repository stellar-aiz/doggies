"""書き出し：検査を通った図形の一覧を SVG にし、意匠（assets/design）に流し込んで 1 つの HTML にする。

位置は layout が決め終えている。ここで決めるのは、図形の描き方・文字の折り返し・色の種類だけである。
検査の警告があれば、ページの先頭に一覧を出し、別の箱を通る線（D2）を色を変えて太く描く。警告が無ければ何も足さない。
"""

import html
import json
import re
from pathlib import Path

from layout import LANE_W, POOL_W, TASK_H, TASK_W, tw

DEFS = """<defs>
<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="ah"/></marker>
<marker id="marrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="9" markerHeight="9" orient="auto"><path d="M1,1 L9,5 L1,9 z" class="mah"/></marker>
<marker id="mstart" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="7" markerHeight="7"><circle cx="5" cy="5" r="3.5" class="mah"/></marker>
</defs>"""

TASK_TAG = {"作業：人がシステムで": "システム", "作業：手作業": "手作業", "作業：システムが自動で": "自動", "作業：種別不明": "？"}
CONF_CLASS = {"推定": " est", "課題": " issue"}


def esc(s) -> str:
    return html.escape("" if s is None else str(s))


def wrap(s: str, maxw: float, size: float, maxlines: int = 3) -> list[str]:
    lines, cur = [], ""
    for c in s:
        if tw(cur + c, size) > maxw:
            lines.append(cur)
            cur = c
        else:
            cur += c
    if cur:
        lines.append(cur)
    if len(lines) > maxlines:
        lines = lines[:maxlines]
        lines[-1] = lines[-1][:-1] + "…"
    return lines


def wrap_name(s: str, maxw: float, size: float) -> list[str]:
    """名前を 2 行までに折る。収まらないときは、括弧の途中ではなく「（」の前で切る。"""
    if tw(s, size) <= maxw:
        return [s]
    head, paren, tail = s.partition("（")
    if paren and head and tw(head, size) <= maxw and tw(paren + tail, size) <= maxw:
        return [head, paren + tail]
    return wrap(s, maxw, size, 2)


def text_block(x, y, lines, size, anchor="middle", cls="lbl", weight=None) -> str:
    w = f' font-weight="{weight}"' if weight else ""
    out = [f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" class="{cls}"{w}>']
    for i, ln in enumerate(lines):
        out.append(f'<tspan x="{x:.1f}" dy="{0 if i == 0 else size * 1.3:.1f}">{esc(ln)}</tspan>')
    out.append("</text>")
    return "".join(out)


def _path(pts) -> str:
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)


def _label(lb, text, cls, box_cls="elblbg") -> str:
    return (f'<rect x="{lb.x:.1f}" y="{lb.y:.1f}" width="{lb.w:.1f}" height="{lb.h:.1f}"'
            + (' rx="3"' if "box" in box_cls else "") + f' class="{box_cls}"/>'
            + text_block(lb.tx, lb.ty, [text], 11, anchor=lb.anchor, cls=cls))


def _badge(x, y) -> str:
    return (f'<g class="badge"><circle cx="{x:.1f}" cy="{y:.1f}" r="8"/>'
            f'<text x="{x:.1f}" y="{y + 4:.1f}" text-anchor="middle" font-size="11">!</text></g>')


# ---------------------------------------------------------------- L2 の業務フロー図

def l2_svg(l2: dict, d, marked=frozenset()) -> str:
    """marked は色を変えて太く描く線の番号（d.edges の添字）。"""
    nodes = {n["id"]: n for n in l2["nodes"]}
    svg =[f'<svg class="diagram" viewBox="0 0 {d.width:.0f} {d.height:.0f}" width="{d.width:.0f}" height="{d.height:.0f}">', DEFS]

    for li, ln in enumerate(d.lanes):
        t, h = ln["top"], ln["height"]
        svg.append(f'<rect x="{POOL_W}" y="{t}" width="{d.width - POOL_W - 10:.0f}" height="{h}" class="lane {"alt" if li % 2 else ""}"/>')
        svg.append(text_block(POOL_W + LANE_W / 2, t + h / 2 + 4, wrap(ln["lane"], LANE_W - 14, 13, 2), 13, cls="lanelbl"))
    y0, y1 = d.lanes[0]["top"], d.lanes[-1]["top"] + d.lanes[-1]["height"]
    svg.append(f'<line x1="{POOL_W + LANE_W}" y1="{y0}" x2="{POOL_W + LANE_W}" y2="{y1}" class="lanesep"/>')
    for p in d.pools:
        t, b = p["top"], p["bottom"]
        svg.append(f'<rect x="0" y="{t}" width="{POOL_W}" height="{b - t}" class="pool"/>')
        svg.append(f'<text transform="translate({POOL_W / 2 + 5},{(t + b) / 2}) rotate(-90)" text-anchor="middle" font-size="13" class="poollbl">{esc(p["name"])}</text>')

    for s in d.shapes.values():
        if s.role == "ext":
            a, top = s.x - s.hw, s.y - s.hh
            svg.append(f'<g class="ext"><rect x="{a:.0f}" y="{top:.0f}" width="{2 * s.hw:.0f}" height="{2 * s.hh:.0f}" rx="3"/>'
                       + text_block(s.x, s.y + 5, [s.id], 13, cls="extlbl") + "</g>")

    labels = []
    for i, e in enumerate(d.edges):
        mark = " crossing" if i in marked else ""
        if e.kind == "seq":
            cls = "seq" + CONF_CLASS.get(e.conf, "") + mark
            svg.append(f'<path d="{_path(e.points)}" class="{cls}" marker-end="url(#arrow)" data-src="{esc(e.src)}" data-dst="{esc(e.dst)}"/>')
            if e.default:
                # 既定の線は根元に斜線を入れる
                (ax, ay), (bx, by) = e.points[0], e.points[1]
                ux, uy = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
                mx, my = ax + ux * 10, ay + uy * 10
                svg.append(f'<line x1="{mx - 5 * uy - 4 * ux:.1f}" y1="{my - 5 * ux - 4 * uy:.1f}" x2="{mx + 5 * uy + 4 * ux:.1f}" y2="{my + 5 * ux + 4 * uy:.1f}" class="defmark"/>')
            if e.label:
                labels.append(_label(e.label, e.text, "elbl"))
        else:
            svg.append(f'<path d="{_path(e.points)}" class="msg{mark}" marker-start="url(#mstart)" marker-end="url(#marrow)" data-src="{esc(e.src)}" data-dst="{esc(e.dst)}"/>')
            if e.label:
                labels.append(_label(e.label, e.text, "elbl msglbl"))

    for s in d.shapes.values():
        if s.role == "node":
            svg.append(_node(nodes[s.id], s))
    svg += labels
    svg.append("</svg>")
    return "".join(svg)


def _node(n: dict, s) -> str:
    x, y, k = s.x, s.y, n["kind"]
    g = [f'<g class="node{CONF_CLASS.get(n["conf"], "")}" data-id="{esc(n["id"])}" tabindex="0">']
    if s.form == "rect":
        g.append(f'<rect x="{x - TASK_W / 2}" y="{y - TASK_H / 2}" width="{TASK_W}" height="{TASK_H}" rx="8" class="shape"/>')
        g.append(text_block(x - TASK_W / 2 + 6, y - TASK_H / 2 + 12, [TASK_TAG.get(k, "")], 9, anchor="start", cls="tag"))
        lines = wrap(n["label"], TASK_W - 16, 12, 2)
        g.append(text_block(x, y + 6 - (len(lines) - 1) * 7.8, lines, 12))
        for si, sname in enumerate(n["system"].split("、")[:2] if n["system"] else []):
            sw = tw(sname, 10) + 12
            sy0 = y + TASK_H / 2 + 4 + si * 17
            g.append(f'<rect x="{x - sw / 2:.1f}" y="{sy0:.1f}" width="{sw:.1f}" height="15" rx="7.5" class="sys"/>'
                     + text_block(x, sy0 + 11, [sname], 10, cls="syslbl"))
    elif s.form == "diamond":
        h = s.hh
        g.append(f'<path d="M{x},{y - h} L{x + h},{y} L{x},{y + h} L{x - h},{y} Z" class="shape"/>')
        if "並行" in k:
            g.append(f'<path d="M{x - 9},{y} L{x + 9},{y} M{x},{y - 9} L{x},{y + 9}" class="mark"/>')
        else:
            g.append(f'<path d="M{x - 7},{y - 7} L{x + 7},{y + 7} M{x + 7},{y - 7} L{x - 7},{y + 7}" class="mark"/>')
        if n["label"]:
            lines = wrap(n["label"], 120, 11, 2)
            g.append(text_block(x, y - h - 8 - (len(lines) - 1) * 14, lines, 11))
    else:
        r = s.hw
        kind = "end" if k == "終了" else ("start" if k.startswith("開始") else "mid")
        g.append(f'<circle cx="{x}" cy="{y}" r="{r}" class="shape ev-{kind}"/>')
        if kind == "mid":
            g.append(f'<circle cx="{x}" cy="{y}" r="{r - 3.5}" class="ev-inner"/>')
        if "タイマー" in k:
            g.append(f'<circle cx="{x}" cy="{y}" r="8" class="icon"/><path d="M{x},{y - 5} L{x},{y} L{x + 4},{y + 2}" class="icon"/>')
        elif "メッセージ" in k:
            g.append(f'<rect x="{x - 8}" y="{y - 5.5}" width="16" height="11" class="icon"/><path d="M{x - 8},{y - 5.5} L{x},{y + 1} L{x + 8},{y - 5.5}" class="icon"/>')
        elif "条件" in k:
            g.append(f'<rect x="{x - 6}" y="{y - 8}" width="12" height="16" class="icon"/><path d="M{x - 3.5},{y - 4} h7 M{x - 3.5},{y} h7 M{x - 3.5},{y + 4} h7" class="icon"/>')
        g.append(text_block(x, y + r + 15, wrap(n["label"], 120, 11, 2), 11))
    if n["gap"] or n["conf"] == "課題":
        g.append(_badge(x + s.hw - 2, y - s.hh + 2))
    g.append("</g>")
    return "".join(g)


# ---------------------------------------------------------------- L1業務間の関係の図

def l1_svg(book: dict, d, marked=frozenset()) -> str:
    """marked は色を変えて太く描く線の番号（d.edges の添字）。"""
    l1_by_name = {v["name"]: v for v in book["l1s"].values()}
    gaps_by_l1 = {code: 0 for code in book["l1s"]}
    for l2 in book["l2s"].values():
        gaps_by_l1[l2["l1"]] += bool(l2["gap"]) + sum(bool(n["gap"]) or n["conf"] == "課題" for n in l2["nodes"])

    svg = [f'<svg class="diagram l1" viewBox="0 0 {d.width:.0f} {d.height:.0f}" preserveAspectRatio="xMidYMid meet" '
           f'style="max-width:{d.width:.0f}px">', DEFS]
    labels = []
    for i, e in enumerate(d.edges):
        cls = ("rel est" if e.conf == "推定" else "rel") + (" crossing" if i in marked else "")
        svg.append(f'<path d="{_path(e.points)}" class="{cls}" marker-end="url(#arrow)" data-src="{esc(e.src)}" data-dst="{esc(e.dst)}"/>')
        labels.append(f'<g class="rellbl" data-src="{esc(e.src)}" data-dst="{esc(e.dst)}">'
                      + _label(e.label, e.text, "elbl", "elblbg box") + "</g>")
    for s in d.shapes.values():
        x, y, w, h = s.x - s.hw, s.y - s.hh, 2 * s.hw, 2 * s.hh
        if s.role == "l1":
            v = l1_by_name[s.id]
            l2 = [book["l2s"][i] for i in v["l2"]]
            drawn = sum(bool(x2["nodes"]) for x2 in l2)
            g = [f'<g class="l1box" data-l1="{esc(v["code"])}" data-name="{esc(s.id)}" tabindex="0">',
                 f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" class="shape"/>',
                 text_block(x + 14, y + 28, [v["code"]], 20, anchor="start", cls="code", weight="700"),
                 text_block(x + w - 14, y + 26, [f"{len(l2)}業務"], 11, anchor="end", cls="muted"),
                 text_block(x + 14, y + 66, wrap_name(s.id, w - 28, 17), 17, anchor="start", weight="700"),
                 text_block(x + 14, y + h - 16, [f"フロー図あり {drawn}／{len(l2)}"], 11, anchor="start", cls="muted")]
            if gaps_by_l1[v["code"]]:
                g.append(_badge(x + w - 30, y + h - 20)
                         + text_block(x + w - 18, y + h - 16, [str(gaps_by_l1[v["code"]])], 11, anchor="start", cls="muted"))
            g.append("</g>")
            svg.append("".join(g))
        elif s.role == "ref":
            v = l1_by_name[s.text]
            lines = wrap_name(f'{v["code"]}　{s.text}', w - 16, 13)
            svg.append(f'<g class="refnode" data-name="{esc(s.id)}" data-ref="{esc(v["code"])}" tabindex="0">'
                       f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" class="shape"/>'
                       + text_block(s.x, s.y + 5 - 8.5 * (len(lines) - 1), lines, 13, weight="700") + "</g>")
        else:
            lines = wrap_name(s.text or s.id, w - 16, 13)
            svg.append(f'<g class="extnode" data-name="{esc(s.id)}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{h / 2}" class="shape"/>'
                       + text_block(s.x, s.y + 5 - 8.5 * (len(lines) - 1), lines, 13) + "</g>")
    svg += labels
    svg.append("</svg>")
    return "".join(svg)


# ---------------------------------------------------------------- ページ

STATUS_MESSAGE = {"未ヒアリング": "まだヒアリングしていないため、業務フロー図はありません。",
                  "対象外": "スコープの外と合意したため、業務フロー図は描きません。"}


def _status(l2: dict) -> str:
    if l2["conf"] in STATUS_MESSAGE:
        return l2["conf"]
    return "課題あり" if any(n["conf"] == "課題" for n in l2["nodes"]) else "確定"


def _json(v) -> str:
    return json.dumps(v, ensure_ascii=False).replace("</", "<\\/")


def _warnings(warnings: list[str], design: Path) -> str:
    if not warnings:
        return ""
    items = "".join(f"<li>{esc(w)}</li>" for w in warnings)
    return (f'<style>\n{(design / "warnings.css").read_text(encoding="utf-8")}</style>'
            f'<details class="checkwarn"><summary>検査の警告 {len(warnings)} 件'
            f'<span>図は書き出しました。ピンク色の太い線は、別の箱の上を通っています。</span></summary><ul>{items}</ul></details>')


def page(book: dict, l1: str, l2s: dict[str, str], design: Path, warnings: list[str] = ()) -> str:
    """l1 は L1 図の SVG、l2s は L2 ID → 業務フロー図の SVG（図の無い L2 は含めない）。warnings は検査の警告。"""
    ov = book["overview"]
    side, sections = [], []
    for code, v in book["l1s"].items():
        side.append(f'<div class="sgroup"><div class="sl1">{esc(code)}　{esc(v["name"])}</div>')
        for lid in v["l2"]:
            l2 = book["l2s"][lid]
            disp = f"{lid[0]}-{lid[1:]}"
            st = _status(l2)
            side.append(f'<a class="sl2 st-{esc(st)}" href="#L2/{esc(lid)}" data-l2="{esc(lid)}"><span class="sid">{esc(disp)}</span>'
                        f'<span class="sname">{esc(l2["name"])}</span><span class="sbadge">{esc(st)}</span></a>')
            head = (f'<div class="l2head"><div class="crumb"><a href="#L1">L1 業務全体</a> › {esc(code)} {esc(v["name"])}</div>'
                    f'<h2><span class="sid">{esc(disp)}</span> {esc(l2["name"])} <span class="sbadge st-{esc(st)}">{esc(st)}</span>'
                    f'<span class="meta">{esc(l2["trigger"])}'
                    + (f'<span class="span">時間スパン：{esc(l2["span"])}</span>' if l2["span"] else "")
                    + '</span></h2></div>')
            if lid in l2s:
                body = f'<div class="canvas" data-l2="{esc(lid)}">{l2s[lid]}</div>'
            else:
                body = (f'<div class="empty"><p>{STATUS_MESSAGE.get(l2["conf"], "業務フロー図はありません。")}</p>'
                        + (f'<p><b>確定していないこと：</b>{esc(l2["gap"])}</p>' if l2["gap"] else "") + "</div>")
            sections.append(f'<section class="l2" id="sec-{esc(lid)}" hidden>{head}{body}</section>')
        side.append("</div>")

    data = {lid: {"name": l2["name"], "l1": l2["l1"], "l1name": book["l1s"][l2["l1"]]["name"], "conf": l2["conf"],
                  "gap": l2["gap"],
                  "nodes": {n["id"]: {k: n[k] for k in ("id", "label", "kind", "participant", "lane", "system", "conf", "gap", "note")}
                            for n in l2["nodes"]},
                  "flows": [{k: f[k] for k in ("src", "dst", "kind", "label", "default", "conf")} for f in l2["flows"]]}
            for lid, l2 in book["l2s"].items()}
    gaps = {"overview": ov.get("確定していないこと", []),
            "rels": [{k: r[k] for k in ("src", "dst", "label", "conf", "gap")} for r in book["rels"] if r["gap"]]}
    first = {code: next((i for i in v["l2"] if i in l2s), v["l2"][0]) for code, v in book["l1s"].items()}
    values = {
        "TITLE": esc((ov.get("文書名") or ["業務フロー"])[0]),
        "SCOPE": esc((ov.get("L0 スコープ") or [""])[0]),
        "STYLES": (design / "styles.css").read_text(encoding="utf-8"),
        "L1SVG": l1,
        "SIDE": "".join(side),
        "L2SECTIONS": "".join(sections),
        "DATA": _json(data),
        "FIRST": _json(first),
        "BOOKGAPS": _json(gaps),
        "APP": (design / "app.js").read_text(encoding="utf-8"),
        "WARNINGS": _warnings(list(warnings), design),
    }
    template = (design / "page.html").read_text(encoding="utf-8")
    # 1 回で置き換える。流し込んだ中身に %…% があっても、もう一度は置き換えない
    return re.sub(r"%([A-Z0-9]+)%", lambda m: values[m.group(1)], template)
