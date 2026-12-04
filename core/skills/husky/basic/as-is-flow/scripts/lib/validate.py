# -*- coding: utf-8 -*-
"""検証（Layer 1）。

成果物の不変則 18 とデータ整合を機械検査し、破れていれば成果物を出力しない
（`fail()` が SystemExit を投げる）。不変則の一覧はこのモジュールが正本で、
`check_*` の各関数と `[N]` のエラー番号が対応する。

**検査は「もう起きないから」と削除しない。** 宣言的レイアウトでは重なり・貫通が
構造的に起きなくなるが、そのとき検査はレイアウトエンジンのリグレッション検知
として働く。
"""

import re

import tokens
from data import (AREAS, CHAINS, FIGS, FLOWS, GAPMAP, GAPS, L2_OF_FIG, PROCS,
                  STATE_LABEL)
from figures import BUILDERS, diag, tasks_of

BPMN_FIGS = CHAINS + FLOWS
HAND_FIGS = tuple(BUILDERS)             # 座標を手で置いている図（凡例・ツリー）
ALL_FIGS = BPMN_FIGS + list(HAND_FIGS)
NODE_CATS = ("event", "task", "call", "gate")


def _label_of(fid, n):
    return diag(fid).n[n].get("_label") or n


def check_hierarchy(err):
    # 不変則 1：すべての L2 はちょうど 1 つの L1 に属する
    owner = {}
    for code, _name, ps in AREAS:
        for p in ps:
            if p["id"] in owner:
                err.append(f"[1] L2 {p['id']} が複数の L1（{owner[p['id']]}, {code}）に属する")
            owner[p["id"]] = code
    # 不変則 2：子を持たない L1 が無い（併せて §3 の分量検査）
    for code, name, ps in AREAS:
        if not ps:
            err.append(f"[2] L1 {code}（{name}）が L2 を持たない")
        elif len(ps) == 1:
            err.append(f"[§3] L1 {code} の L2 が 1 個だけ。L1 の切り方が細かい")
        elif len(ps) >= 9:
            err.append(f"[§3] L1 {code} の L2 が {len(ps)} 個。L1 が粗い")
    if not 5 <= len(AREAS) <= 8:
        err.append(f"[§10] L1 が {len(AREAS)} 個。5〜8 個が目安から外れている")
    # 不変則 3：すべての L3 はちょうど 1 つの L2 に属する
    # （L3 = ③の図の Task。図は 1 L2 に対応するので、Task 名の一意性で検査する）
    seen = {}
    for fid in FLOWS:
        l2 = L2_OF_FIG[fid]
        for n in tasks_of(fid):
            key = _label_of(fid, n)
            if key in seen:
                err.append(f"[3] L3「{key}」が L2 {seen[key]} と {l2} の両方に現れる")
            seen[key] = l2


def check_fig_map(err):
    for pid, p in PROCS.items():
        owns = [f for f in FLOWS if L2_OF_FIG[f] == pid]
        if p["state"] in ("fixed", "issue"):
            # 不変則 4：確定／課題の L2 はちょうど 1 枚の③を持つ
            if len(owns) != 1:
                err.append(f"[4] L2 {pid}（{STATE_LABEL[p['state']]}）の③が {len(owns)} 枚")
            if p.get("fig") not in FIGS:
                err.append(f"[4] L2 {pid} の fig 指定が実在しない")
        else:
            # 不変則 5：未ヒアリング／対象外の L2 は③を持たず、理由ページを持つ
            if owns or p.get("fig"):
                err.append(f"[5] L2 {pid}（{STATE_LABEL[p['state']]}）が③を持っている")
            if not p.get("why"):
                err.append(f"[5] L2 {pid} に「業務フローを描いていない理由」が無い")
            if p["state"] == "gap" and not p.get("need"):
                err.append(f"[5] 未ヒアリングの L2 {pid} に「描くために必要なもの」が無い")
            if p["state"] == "out" and not p.get("basis"):
                err.append(f"[5] 対象外の L2 {pid} に分界の根拠が無い")
    # 不変則 6：②の Call Activity はすべて実在する L2 を指す
    in_chain = set()
    for fid in CHAINS:
        for n, v in diag(fid).n.items():
            if v["cat"] != "call":
                continue
            if v.get("l2") not in PROCS:
                err.append(f"[6] {fid} の Call Activity が実在しない L2 {v.get('l2')} を指す")
            else:
                in_chain.add(v["l2"])
    # 不変則 7：③を持つすべての L2 が、いずれかの②に現れる
    for fid in FLOWS:
        if L2_OF_FIG[fid] not in in_chain:
            err.append(f"[7] ③を持つ L2 {L2_OF_FIG[fid]} が②のどこにも現れない")
    # §3 の分量検査：③の Task 数
    for fid in FLOWS:
        n = len(tasks_of(fid))
        if n < 5:
            err.append(f"[§3] {fid} の Task が {n} 個。L2 が細かい")
        if n > 20:
            err.append(f"[§3] {fid} の Task が {n} 個。L2 が粗い")


def check_map(err):
    """不変則 3 の機械化：①のマップが全 L1・全 L2 を漏らさず載せているか。

    これが抜けていると「図から静かに落ちる」形で壊れる——出力は成立して
    しまうので、目視でしか気づけない。実際に L1 の x を決め打ちしていた頃、
    L1 を 1 つ増やすと 6 個目が図から消え、どの検査も止めなかった。
    """
    svg = diag("map-l1").svg("")
    for q in PROCS:
        if f"data-proc='{q}'" not in svg:
            err.append(f"[3] ①のマップに L2 {q} の箱が無い")
    for code, name, _ps in AREAS:
        if f"{code}. {name}" not in svg:
            err.append(f"[3] ①のマップに L1 {code}（{name}）の箱が無い")
    # マップの中身が図の外にはみ出していないか（幅の算出漏れの検知）
    d = diag("map-l1")
    for m in re.finditer(r"<rect x='([-\d.]+)' y='([-\d.]+)' "
                         r"width='([\d.]+)' height='([\d.]+)'", svg):
        x, y, w, h = (float(v) for v in m.groups())
        if x < 0 or y < 0 or x + w > d.w or y + h > d.h:
            err.append(f"[3] ①のマップの箱（{x},{y},{w}×{h}）が図の外に出ている "
                       f"（図は {d.w}×{d.h}）")


def _splits_reaching(d, m, seq):
    """合流ゲートウェイ m の各入力を後方に辿り、最初に見つかる分岐ゲートウェイの種類を返す。"""
    kinds = set()
    for f in [x for x in seq if x["b"] == m]:
        stack, seen = [f["a"]], set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            v = d.n[cur]
            if v["cat"] == "gate" and len([x for x in seq if x["a"] == cur]) >= 2:
                kinds.add(v["gkind"])
                continue
            stack += [x["a"] for x in seq if x["b"] == cur]
    return kinds


def check_bpmn(err):
    for fid in BPMN_FIGS:
        d = diag(fid)
        seq = [f for f in d.flows if f["kind"] == "seq"]
        msg = [f for f in d.flows if f["kind"] == "msg"]
        dat = [f for f in d.flows if f["kind"] == "data"]
        # 不変則 8・9
        for pid, pi in d.pools.items():
            if pi["blackbox"]:
                if not any(f["a"] == pid or f["b"] == pid for f in msg):
                    err.append(f"[8] {fid} の Black Box Pool {pid} に Message Flow が無い")
                continue
            starts = [n for n, v in d.n.items()
                      if v["cat"] == "event" and v["pool"] == pid and v["ekind"] == "start"]
            ends = [n for n, v in d.n.items()
                    if v["cat"] == "event" and v["pool"] == pid and v["ekind"] == "end"]
            if not starts:
                err.append(f"[8] {fid} の Pool {pid} に Start Event が無い")
            if not ends:
                err.append(f"[8] {fid} の Pool {pid} に End Event が無い")
            for n in starts:
                t = d.n[n].get("etype")
                if not t:
                    err.append(f"[9] {fid} の Start Event {n} に型が無い")
                elif t == "none" and not d.n[n].get("gap"):
                    err.append(f"[9] {fid} の None Start Event {n} が残課題 ID を持たない")
        # 不変則 10・11・12
        for f in d.flows:
            pa, pb = d.n[f["a"]]["pool"], d.n[f["b"]]["pool"]
            if f["kind"] == "data":
                continue
            if f["kind"] == "seq" and pa != pb:
                err.append(f"[10] {fid} の Sequence Flow {f['a']}→{f['b']} が Pool を跨いでいる")
            if pa != pb and f["kind"] != "msg":
                err.append(f"[11] {fid} の Pool を跨ぐ接続 {f['a']}→{f['b']} が Message Flow でない")
            if f["kind"] == "msg" and pa == pb:
                err.append(f"[12] {fid} の同一 Pool 内に Message Flow {f['a']}→{f['b']} がある")
        # 不変則 13・14
        for n, v in d.n.items():
            if v["cat"] != "gate":
                continue
            outs = [f for f in seq if f["a"] == n]
            ins = [f for f in seq if f["b"] == n]
            if len(outs) >= 2:
                if v["gkind"] == "xor":
                    if any(not f["label"] for f in outs):
                        err.append(f"[13] {fid} の {n} に条件ラベルの無い出力フローがある")
                    nd = [f for f in outs if f["default"]]
                    if len(nd) != 1:
                        err.append(f"[13] {fid} の {n} の既定フローが {len(nd)} 本（1 本であること）")
                elif any(f["label"] for f in outs):
                    err.append(f"[13] {fid} の Parallel Gateway {n} に条件ラベルが付いている")
            if len(ins) >= 2:
                kinds = _splits_reaching(d, n, seq)
                if kinds and kinds != {v["gkind"]}:
                    err.append(f"[14] {fid} の合流 {n}（{v['gkind']}）に対する分岐が "
                               f"{sorted(kinds)} で種類が食い違う")
        # 不変則 15
        for n, v in d.n.items():
            if v["cat"] in ("store", "dobj"):
                if not any(f["a"] == n or f["b"] == n for f in dat):
                    err.append(f"[15] {fid} のデータ要素 {n} に Data Association が無い")
                continue
            if v["cat"] not in NODE_CATS:
                continue
            si = len([f for f in seq if f["b"] == n])
            so = len([f for f in seq if f["a"] == n])
            mi = len([f for f in msg if f["b"] == n])
            ek = v.get("ekind")
            if ek == "start":
                if so == 0 or si != 0:
                    err.append(f"[15] {fid} の Start Event {n} の接続が不正（入{si}／出{so}）")
            elif ek == "end":
                if si == 0 or so != 0:
                    err.append(f"[15] {fid} の End Event {n} の接続が不正（入{si}／出{so}）")
            else:
                if si + mi == 0 or so == 0:
                    err.append(f"[15] {fid} の孤立ノード {n}（入{si}+msg{mi}／出{so}）")


def check_meta(err):
    # 不変則 16：すべての「推定」「未ヒアリング」要素が実在する残課題 ID を参照する
    for fid in BPMN_FIGS:
        d = diag(fid)
        for n, v in d.n.items():
            if v["cat"] == "note" or v.get("tone") not in ("est", "gap"):
                continue
            g = v.get("gap")
            if not g:
                err.append(f"[16] {fid} の {v['tone']} 要素 {n} が残課題 ID を持たない")
            elif g not in GAPMAP:
                err.append(f"[16] {fid} の {n} が実在しない残課題 {g} を参照する")
        for f in d.flows:
            if f.get("tone") != "est":
                continue
            if not f.get("gap"):
                err.append(f"[16] {fid} の推定フロー {f['a']}→{f['b']} が残課題 ID を持たない")
            elif f["gap"] not in GAPMAP:
                err.append(f"[16] {fid} の推定フローが実在しない残課題 {f['gap']} を参照する")
    for pid, p in PROCS.items():
        if p["state"] == "gap":
            if p.get("gap") not in GAPMAP:
                err.append(f"[16] 未ヒアリングの L2 {pid} が実在する残課題 ID を持たない")
    # 不変則 17：残課題がすべて実在する L2 または図の要素を指す
    for g in GAPS:
        for q in g["procs"]:
            if q not in PROCS:
                err.append(f"[17] {g['id']} が実在しない L2 {q} を指す")
        for f in g["figs"]:
            if f not in FIGS:
                err.append(f"[17] {g['id']} が実在しない図 {f} を指す")
        if not g["procs"] and not g["figs"] and g.get("scope") != "doc":
            err.append(f"[17] {g['id']} が何も指していない"
                       '（本書全体に掛かる課題なら scope = "doc" を宣言する）')


def _rect(v, shrink=0.0):
    """ノードの矩形。ゲートウェイは菱形なので外接矩形を絞って近似する。"""
    k = 0.62 if v["cat"] == "gate" else 1.0
    w, h = v["w"] * k - 2 * shrink, v["h"] * k - 2 * shrink
    return (v["cx"] - w / 2, v["cy"] - h / 2, v["cx"] + w / 2, v["cy"] + h / 2)


def _seg_hits_rect(a, b, r):
    """線分が矩形の内部を通るか（Liang-Barsky）。辺に接するだけなら通らない扱い。"""
    x0, y0 = a
    x1, y1 = b
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for pq in ((-dx, x0 - r[0]), (dx, r[2] - x0), (-dy, y0 - r[1]), (dy, r[3] - y0)):
        p_, q_ = pq
        if p_ == 0:
            if q_ < 0:
                return False
            continue
        t = q_ / p_
        if p_ < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 >= t1:
            return False
    return True


LAYOUT_BOXES = ("task", "call", "gate", "event", "store", "dobj", "note")


def check_layout(err):
    """図の幾何的な衝突を検査する。

    §11 の一覧には無いが、性質は同じ（機械的に検査でき、破れていれば出さない）。
    ノードどうしの重なりと、フローがノード・注記の内部を貫く状態を止める。
    描いた本人には見えにくく、読み手には一目で分かる壊れ方なので機械に見せる。
    """
    for fid in BPMN_FIGS:
        d = diag(fid)
        boxes = [(n, v) for n, v in d.n.items() if v["cat"] in LAYOUT_BOXES]
        # (a) ノードどうしが重ならない
        for i, (n1, v1) in enumerate(boxes):
            r1 = _rect(v1, 1.0)
            for n2, v2 in boxes[i + 1:]:
                r2 = _rect(v2, 1.0)
                if r1[0] < r2[2] and r2[0] < r1[2] and r1[1] < r2[3] and r2[1] < r1[3]:
                    err.append(f"[配置] {fid}：{n1} と {n2} が重なっている")
        # (b) フローがノード・注記を貫かない（両端のノードは除く）
        for f in d.paths:
            skip = {f["a"], f["b"]}
            for i in range(len(f["pts"]) - 1):
                a, b = f["pts"][i], f["pts"][i + 1]
                for n, v in boxes:
                    if n in skip:
                        continue
                    if _seg_hits_rect(a, b, _rect(v, 2.0)):
                        err.append(f"[配置] {fid}：フロー {f['a']}→{f['b']} が "
                                   f"{n}（{v['cat']}）を貫いている")
        # (a2) 帯に置かれた Black Box Pool がノード・データ要素と重ならない。
        # blackbox は boxes に入れない——Pool の縁沿いを走る Message Flow を
        # (b) が貫通と誤検出するため、矩形どうしの重なりだけを見る
        for bb, bv in ((n, v) for n, v in d.n.items() if v["cat"] == "blackbox"):
            r1 = _rect(bv, 1.0)
            for n2, v2 in boxes:
                r2 = _rect(v2, 1.0)
                if r1[0] < r2[2] and r2[0] < r1[2] and r1[1] < r2[3] and r2[1] < r1[3]:
                    err.append(f"[配置] {fid}：Black Box Pool {bb} と "
                               f"{n2}（{v2['cat']}）が重なっている")
        # (b2) フローの条件ラベルがノード・注記に隠れない
        for lb in d.labels:
            rl = _rect(lb, 1.0)
            for n, v in boxes:
                r2 = _rect(v, 1.0)
                if rl[0] < r2[2] and r2[0] < rl[2] and rl[1] < r2[3] and r2[1] < rl[3]:
                    err.append(f"[配置] {fid}：フローのラベル（{lb['cx']:.0f},"
                               f"{lb['cy']:.0f}）が {n}（{v['cat']}）に重なっている")
        # (c) 注記の引き出し線が他のノードを貫かない
        for n, v in d.n.items():
            if v["cat"] != "note" or not v.get("_lead"):
                continue
            a, b = v["_lead"]
            for m, w in boxes:
                if m == n or m == v.get("_attach"):
                    continue
                if _seg_hits_rect(a, b, _rect(w, 2.0)):
                    err.append(f"[配置] {fid}：注記 {n} の引き出し線が "
                               f"{m}（{w['cat']}）を貫いている")


# =====================================================================
#  テキストの外形（サイズを上げたときに静かに壊れるところ）
# =====================================================================

_TEXT = re.compile(r"<text x='([-\d.]+)' y='([-\d.]+)' class='([^']+)' "
                   r"text-anchor='(\w+)'([^>]*)>(.*?)</text>", re.S)
_TSPAN = re.compile(r"<tspan[^>]*>(.*?)</tspan>", re.S)


def check_text_fit(err):
    """図のテキストが図（viewBox）の外に出ていないか。

    はみ出したテキストは**切れて消える**だけで、出力自体は成立する——
    文字サイズを上げたときにいちばん起きやすく、目視でしか気づけない
    壊れ方なので機械に見せる。幅は tokens.text_w の見積り。
    """
    for fid in ALL_FIGS:
        d = diag(fid)
        for m in _TEXT.finditer(d.svg("")):
            x, y, cls, anchor = (float(m.group(1)), float(m.group(2)),
                                 m.group(3).split()[0], m.group(4))
            rotated = "rotate" in m.group(5)
            lines = _TSPAN.findall(m.group(6)) or [m.group(6)]
            fs = tokens.size(cls)
            w = max(tokens.text_w(t, fs) for t in lines)
            # 回転しているテキスト（Pool 名）は y を中心に縦へ伸びる
            c, lim = (y, d.h) if rotated else (x, d.w)
            lo = {"middle": c - w / 2.0, "start": c}.get(anchor, c - w)
            if lo < -0.5 or lo + w > lim + 0.5:
                err.append(f"[文字] {fid}：{cls} が図の外に出ている "
                           f"（{lo:.0f}..{lo + w:.0f} / 0..{lim}）"
                           f"：{lines[0][:24]}")


def check_caption_overlap(err):
    """手置きの図のラベルどうしが重なっていないか。

    凡例 2 枚は座標を手で置いてある（`figures.py`）。文字サイズを上げると
    ラベルが伸びて隣に食い込むが、図形の検査（`check_layout`）は
    ラベルを見ていないので素通りしてしまう。
    """
    for fid in HAND_FIGS:
        caps = diag(fid).captions
        for i, a in enumerate(caps):
            for b in caps[i + 1:]:
                if (abs(a["cx"] - b["cx"]) < (a["w"] + b["w"]) / 2.0 - 1
                        and abs(a["cy"] - b["cy"]) < (a["h"] + b["h"]) / 2.0 - 1):
                    err.append(f"[文字] {fid}：ラベルが重なっている "
                               f"「{a['text'][:20]}」と「{b['text'][:20]}」")


def check_doc(doc, navhtml, err):
    # 不変則 18：目次のすべての飛び先が実在し、すべてのページが目次から到達できる
    for href in set(re.findall(r"href='#([^']+)'", doc)):
        if f"id='{href}'" not in doc:
            err.append(f"[18] アンカー #{href} の飛び先が無い")
    views = set(re.findall(r"class='view' id='([^']+)'", doc))
    for v in set(re.findall(r"data-view='([^']+)'", doc)):
        if v not in views:
            err.append(f"[18] data-view='{v}' に対応するページが無い")
    reach = set(re.findall(r"data-view='([^']+)'", navhtml))
    for v in sorted(views - reach):
        err.append(f"[18] ページ {v} へ到達する目次項目が無い")
    # 描画条件（過去に実際に壊れた箇所の再発防止）
    for tag in re.findall(r"<text [^>]*>", doc):
        if "dominant-baseline" not in tag:
            err.append(f"[描画] dominant-baseline の無い <text>: {tag[:70]}")
            break
    for tag in re.findall(r"<svg[^>]*>", doc):
        if "width=" not in tag:
            err.append(f"[描画] width 属性の無い <svg>: {tag[:70]}")
            break
    for pid in set(re.findall(r"data-proc='([^']+)'", doc)):
        if pid not in PROCS and pid != "None":
            err.append(f"[描画] data-proc='{pid}' に対応する L2 が無い")
    # 不変則 16 の残り：本文・注記に書かれた [G-xx] の言及がすべて実在するか。
    # `gap=` 属性での参照は上の check_meta が見ている。注記や散文の中に直接
    # 書かれた ID もここで見る。見ないと、台帳の ID を改名したときに注記だけが
    # 存在しない ID を指した状態で出力されてしまう。
    for g in sorted(set(re.findall(r"\[(G-\d+)\]", doc))):
        if g not in GAPMAP:
            err.append(f"[16] 本文または注記が実在しない残課題 {g} を参照している")



def fail(err):
    if err:
        raise SystemExit("成果物の不変則が破れています（出力を中止）:\n  - "
                         + "\n  - ".join(err))
