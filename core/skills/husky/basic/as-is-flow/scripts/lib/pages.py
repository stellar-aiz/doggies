# -*- coding: utf-8 -*-
"""ページの組み立て（Layer 3）。

`src/sections/*.md` の散文と、`src/data.toml` から導出される表・図・台帳を
組み合わせて各ページの HTML を作る。ここに散文の文字列は 1 つも無い
——文言はすべて `src/sections/*.md` にある。
"""

from data import (AREAS, CAP, CHAINS, CROSS_ROWS, DUP_ROWS, FIGS, GAPS,
                  L2_OF_FIG, MINUTES, MM, PROC_AREA, PROCS, SRC, STATE_LABEL,
                  TIME_ROWS, L0, pid)
import paths
from figures import diag, svg, tasks_of
from render import esc

SECTIONS = paths.src("sections")


def plabel(l2):
    """表示用の L2 見出し文字列（ID + 名前）。"""
    return f"{pid(l2)} {esc(PROCS[l2]['name'])}"


def cap(fid):
    """図の説明。等倍表示のため横に溢れる図には、その旨を添える（§9）。"""
    t = CAP[fid]
    if diag(fid).w > 1200:
        t += "　この図は等倍で表示している（縮小すると文字が読めなくなるため）。" \
             "横に溢れる分は図の枠の中で横スクロールできる。"
    return esc(t)


def gap_list(fid):
    """図の直下に置く「この図で確定していないこと」。台帳（GAPS）から導出する。"""
    rows = [g for g in GAPS if fid in g["figs"]]
    o = ["<h4>この図で確定していないこと</h4>"]
    if not rows:
        return "".join(o + ["<p class='note-b'>この図に紐づく残課題は無い。</p>"])
    o.append("<ul class='gap'>")
    for g in rows:
        o.append(f"<li><b class='g'>[{g['id']}]</b> {esc(g['text'])} "
                 f"→ 確認の手段：{esc(g['need'])}。</li>")
    o.append("</ul>")
    return "".join(o)


def src_list(fid):
    o = ["<h4>根拠</h4>"]
    for t, s in SRC[fid]:
        o.append(f"<blockquote>{esc(t)}<span class='src'>{esc(s)}</span></blockquote>")
    return "".join(o)



# =====================================================================
#  目次（1 項目 = 1 ページ）と各ページ
# =====================================================================

def nav():
    o = ["<nav class='sidenav' aria-label='目次'>", "<p class='navtitle'>目次</p>", "<ol>"]
    o.append("<li class='lv1'><a href='#s1' data-view='v-s1'>"
             "1. 本書の位置づけと記法ルール</a></li>")
    o.append("<li class='lv1'><a href='#s2' data-view='v-s2'>2. 業務領域（L1）</a></li>")
    o.append("<li class='lv1'><details class='sec'><summary>"
             "<a href='#s3' data-view='v-s3'>3. 業務プロセスの詳細（L2）</a></summary>")
    for code, name, procs in AREAS:
        o.append(f"<details><summary>{code}. {esc(name)}</summary><ul>")
        for pr in procs:
            o.append(f"<li class='l2nav s-{pr['state']}'><a href='#{pr['id']}' "
                     f"data-view='v-{pr['id']}' data-proc='{pr['id']}'>"
                     f"{plabel(pr['id'])}</a></li>")
        o.append("</ul></details>")
    o.append("</details></li>")
    o.append("<li class='lv1'><details class='sec'><summary>"
             "<a href='#s4' data-view='v-s4'>4. 業務プロセス間の連携</a></summary><ul>")
    for i, fid in enumerate(CHAINS, 1):
        o.append(f"<li class='lv2'><a href='#{fid}' data-view='v-{fid}'>"
                 f"4.{i} {esc(FIGS[fid]['title'])}</a></li>")
    o.append("</ul></details></li>")
    o.append("<li class='lv1'><a href='#s5' data-view='v-s5'>"
             "5. フロー図に表現できない事実</a></li>")
    o.append("<li class='lv1'><a href='#s6' data-view='v-s6'>6. 残課題</a></li>")
    o.append("</ol>")
    o.append("<p class='navlegend'>L2 名の左の四角が本書のカバレッジ。"
             "赤＝課題あり（業務フロー図を持つ）／白・破線＝未ヒアリング（図を持たない）／"
             "灰＝対象外。</p>")
    o.append("</nav>")
    return "".join(o)


def _seq_step(d, n, back):
    """n から Sequence Flow を辿り、最初に出会う Call Activity の L2 を返す。

    Event・Gateway は跨いで進む（②では L2 と L2 のあいだに置かれるだけなので）。
    Message Flow・Data Association は辿らない——受け渡しであって順序ではない。
    """
    seq = [f for f in d.flows if f["kind"] == "seq"]
    nxt = lambda cur: [f["a"] if back else f["b"] for f in seq
                       if (f["b"] if back else f["a"]) == cur]
    out, seen, stack = [], set(), nxt(n)
    while stack:
        cur = stack.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        if d.n[cur]["cat"] == "call":
            out.append(d.n[cur]["l2"])
        else:
            stack += nxt(cur)
    return out


def chain_no(fid):
    """②のシナリオの章番号（4.1〜）。"""
    return f"4.{CHAINS.index(fid) + 1}"


def chain_order(fid):
    """②の中の Call Activity の読み順（左→右、Pool を跨ぐ受け渡しを含む）。"""
    d = diag(fid)
    return {v["l2"]: i + 1 for i, v in enumerate(
        [v for v in d.n.values() if v["cat"] == "call"])}


def _plink(l2):
    return f"<a href='#{l2}' data-view='v-{l2}' data-proc='{l2}'>{plabel(l2)}</a>"


def chain_pos(l2):
    """この L2 の前後にどの L2 が来るかを、シナリオごとに 1 行で示す（②から導出）。"""
    rows = []
    for fid in CHAINS:
        d = diag(fid)
        ns = [n for n, v in d.n.items() if v["cat"] == "call" and v.get("l2") == l2]
        for n in ns:
            edge = "<span class='note-b'>（このシナリオの%s）</span>"
            pv = "、".join(_plink(x) for x in _seq_step(d, n, True)) or edge % "起点"
            nx = "、".join(_plink(x) for x in _seq_step(d, n, False)) or edge % "終点"
            rows.append(
                f"<li><a href='#{fid}' data-view='v-{fid}'>{chain_no(fid)} "
                f"{esc(FIGS[fid]['title'])}</a>：{pv}"
                f"　→　<b>{pid(l2)} この業務プロセス</b>　→　{nx}</li>")
    if not rows:
        # 現れない理由は状態で違う（未ヒアリングなら連携も未ヒアリング、
        # 対象外なら記述しないから）
        why = ("本フェーズの記述対象外であるため" if PROCS[l2]["state"] == "out"
               else "連携そのものが未ヒアリングであるため")
        return (f"<p class='note-b'>この L2 は{why}、4 章のどのシナリオにも"
                "現れない。</p>")
    return ("<p class='sent'><b>前後の業務プロセス（4 章から導出）：</b></p>"
            "<ul class='chainpos'>" + "".join(rows) + "</ul>")


def chain_matrix():
    """L2 × シナリオの一覧表。どの L2 がどのシナリオの何番目に現れるかを 1 枚で示す。"""
    ords = {fid: chain_order(fid) for fid in CHAINS}
    o = ["<table class='mx'><thead><tr><th>L1</th><th>業務プロセス（L2）</th><th>状態</th>"]
    for fid in CHAINS:
        o.append(f"<th><a href='#{fid}' data-view='v-{fid}'>{chain_no(fid)}<br>"
                 f"{esc(FIGS[fid]['title'].split('（')[0])}</a></th>")
    o.append("</tr></thead><tbody>")
    for code, area, procs in AREAS:
        for i, pr in enumerate(procs):
            head = f"<td rowspan='{len(procs)}'>{code}. {esc(area)}</td>" if i == 0 else ""
            o.append(f"<tr>{head}<td>{_plink(pr['id'])}</td>"
                     f"<td><span class='tag {pr['state']}'>"
                     f"{STATE_LABEL[pr['state']]}</span></td>")
            for fid in CHAINS:
                k = ords[fid].get(pr["id"])
                o.append(f"<td class='c'>{k}</td>" if k
                         else "<td class='c note-b'>—</td>")
            o.append("</tr>")
    o.append("</tbody></table>")
    return "".join(o)


def chain_page(fid):
    f = FIGS[fid]
    cas = [v["l2"] for v in diag(fid).n.values() if v["cat"] == "call"]
    links = "、".join(
        f"<a href='#{c}' data-view='v-{c}' data-proc='{c}'>{plabel(c)}</a>"
        for c in cas)
    o = [f"<h2 id='{fid}'>{chain_no(fid)} {esc(f['title'])}</h2>",
         f"<p class='figspan'>{esc(f['span'])}　｜　この図が呼び出す業務プロセス：{links}</p>",
         f"<div class='mm'>{esc(MM[fid])}</div>",
         f"<figure><div class='figbox'>{svg(fid)}</div>"
         f"<figcaption>{cap(fid)}</figcaption></figure>",
         src_list(fid), gap_list(fid)]
    return "".join(o)


def flow_page(fid):
    l2 = L2_OF_FIG[fid]
    p = PROCS[l2]
    code, area = PROC_AREA[l2]
    ntask = len(tasks_of(fid))
    o = [f"<h2 id='{l2}'>{plabel(l2)}</h2>",
         f"<p class='figspan'>{code}. {esc(area)}　"
         f"<span class='tag {p['state']}'>{STATE_LABEL[p['state']]}</span>"
         f"　｜　L3（Task）{ntask} 個</p>",
         f"<p class='sent'><b>この業務プロセスの範囲：</b>{esc(p['sentence'])}</p>",
         chain_pos(l2),
         f"<div class='mm'>{esc(MM[fid])}</div>",
         f"<figure><div class='figbox'>{svg(fid)}</div>"
         f"<figcaption>{cap(fid)}</figcaption></figure>",
         src_list(fid), gap_list(fid)]
    return "".join(o)


def reason_page(l2):
    """未ヒアリング／対象外の L2 のページ。③の図を持たない代わりの「理由ページ」（§6・§11-5）。"""
    p = PROCS[l2]
    code, area = PROC_AREA[l2]
    o = [f"<h2 id='{l2}'>{plabel(l2)}</h2>",
         f"<p class='figspan'>{code}. {esc(area)}　"
         f"<span class='tag {p['state']}'>{STATE_LABEL[p['state']]}</span></p>",
         f"<p class='sent'><b>この業務プロセスの範囲：</b>{esc(p['sentence'])}</p>",
         chain_pos(l2),
         # 「この業務プロセスは③を持たない」旨の前置きは置かない。状態タグと
         # 下表の「業務フローを描いていない理由」で読み取れるため（冗長だという指摘で削除）
         "<table><tbody>",
         f"<tr><th style='width:15em'>業務フローを描いていない理由</th>"
         f"<td>{esc(p['why'])}</td></tr>"]
    if p["state"] == "gap":
        o.append(f"<tr><th>描くために必要なもの</th><td>{esc(p['need'])}</td></tr>")
        o.append(f"<tr><th>残課題 ID</th><td><a href='#s6' data-view='v-s6'>"
                 f"{p['gap']}</a></td></tr>")
    else:
        o.append(f"<tr><th>分界の根拠</th><td>{esc(p['basis'])}</td></tr>")
    o.append("</tbody></table>")
    if p["state"] == "gap":
        o.append("<p class='note-b'>この L2 は②の連携図に白・破線の Call Activity として"
                 "現れている。Call Activity が参照する先が未定義である、というのが実態そのままの"
                 "表現であり、次回ヒアリングの依頼事項がこの 1 点に定まる。</p>")
    return "".join(o)


def ledger():
    o = ["<table class='ledger'><thead><tr><th>ID</th><th>対象</th>"
         "<th>確定していないこと</th><th>確認の手段</th><th>状態</th></tr></thead><tbody>"]
    for g in GAPS:
        tgt = []
        for q in g["procs"]:
            tgt.append(f"<a href='#{q}' data-view='v-{q}' data-proc='{q}'>"
                       f"{plabel(q)}</a>")
        for f in g["figs"]:
            if FIGS[f]["kind"] == "chain":
                tgt.append(f"<a href='#{f}' data-view='v-{f}'>{esc(FIGS[f]['title'])}</a>")
        cls = "state-open" if g["state"] == "open" else "state-done"
        lab = "未確認" if g["state"] == "open" else "解消"
        o.append(f"<tr id='{g['id']}'><td class='id'>{g['id']}</td>"
                 f"<td>{'<br>'.join(tgt) or '本書全体'}</td>"
                 f"<td>{esc(g['text'])}</td><td>{esc(g['need'])}</td>"
                 f"<td class='st'><span class='{cls}'>{lab}</span></td></tr>")
    o.append("</tbody></table>")
    return "".join(o)


def uncovered():
    o = ["<table><thead><tr><th>業務プロセス（L2）</th><th>区分</th><th>理由</th>"
         "<th>描くために必要なもの／分界の根拠</th></tr></thead><tbody>"]
    for code, area, procs in AREAS:
        for pr in procs:
            if pr["state"] in ("fixed", "issue"):
                continue
            o.append(f"<tr><td><a href='#{pr['id']}' data-view='v-{pr['id']}' "
                     f"data-proc='{pr['id']}'>{plabel(pr['id'])}</a>"
                     f"<br><span class='note-b'>{code}. {esc(area)}</span></td>"
                     f"<td><span class='tag {pr['state']}'>"
                     f"{STATE_LABEL[pr['state']]}</span></td>"
                     f"<td>{esc(pr['why'])}</td>"
                     f"<td>{esc(pr.get('need') or pr.get('basis'))}</td></tr>")
    o.append("</tbody></table>")
    return "".join(o)


# =====================================================================
#  src/sections/*.md の散文と、そこに差し込む導出値
# =====================================================================

def _rows_l2_sentences():
    """2.1 の表。L1 × L2 × 状態 × 範囲（開始 → 完了）。"""
    o = []
    for code, area, procs in AREAS:
        for i, pr in enumerate(procs):
            head = (f"<td rowspan='{len(procs)}'>{code}. {esc(area)}</td>") if i == 0 else ""
            o.append(f"<tr>{head}<td><a href='#{pr['id']}' data-view='v-{pr['id']}' "
                     f"data-proc='{pr['id']}'>{plabel(pr['id'])}</a></td>"
                     f"<td><span class='tag {pr['state']}'>"
                     f"{STATE_LABEL[pr['state']]}</span></td>"
                     f"<td>{esc(pr['sentence'])}</td></tr>")
    return "".join(o)


def _rows_l2_pages():
    """3 章冒頭の表。各 L2 が業務フロー図を持つか理由ページを持つか。"""
    o = []
    for code, area, procs in AREAS:
        for pr in procs:
            fid = pr.get("fig")
            nt = str(len(tasks_of(fid))) + " 個" if fid else "—"
            kind = "業務フロー図" if fid else "理由ページ"
            o.append(f"<tr><td>{code}. {esc(area)}</td>"
                     f"<td><a href='#{pr['id']}' data-view='v-{pr['id']}' "
                     f"data-proc='{pr['id']}'>{plabel(pr['id'])}</a></td>"
                     f"<td><span class='tag {pr['state']}'>"
                     f"{STATE_LABEL[pr['state']]}</span></td>"
                     f"<td>{nt}</td><td>{kind}</td></tr>")
    return "".join(o)


def _rows_dup_matrix():
    """5.1 の表。同一情報 × 格納先。記号の色は状態色のトークンから引く。"""
    cmap = {"◎": "var(--ok)", "○": "var(--est)", "△": "var(--issue)", "": ""}
    o = []
    for info, cells, procs in DUP_ROWS:
        o.append(f"<tr><td>{esc(info)}</td>")
        for v in cells:
            o.append(f"<td class='c' style='color:{cmap[v]}'>{v}</td>")
        o.append("<td class='note-b'>" + "、".join(
            f"<a href='#{q}' data-view='v-{q}' data-proc='{q}'>{plabel(q)}</a>"
            for q in procs) + "</td></tr>")
    return "".join(o)


def _rows_time_facts():
    """5.2 の表。図に描けなかった所要時間・件数。"""
    o = []
    for r in TIME_ROWS:
        o.append(f"<tr><td>{esc(r[0])}</td><td>{esc(r[1])}</td>"
                 f"<td class='note-b'>{esc(r[2])}</td>"
                 f"<td class='note-b'>{esc(r[3])}</td></tr>")
    return "".join(o)


def _rows_cross_l2():
    """5.3 の表。複数の L2 に跨る構造的課題。"""
    o = []
    for t, ps, s in CROSS_ROWS:
        o.append(f"<tr><td>{esc(t)}</td><td>" + "<br>".join(
            f"<a href='#{q}' data-view='v-{q}' data-proc='{q}'>{plabel(q)}</a>"
            for q in ps) + f"</td><td class='note-b'>{esc(s)}</td></tr>")
    return "".join(o)


def counts():
    """散文が参照するカバレッジの数。すべて正本データから数える。"""
    return {
        "n_procs": len(PROCS),
        "n_flow": len([f for f in FIGS.values() if f["kind"] == "flow"]),
        "n_issue": sum(1 for p in PROCS.values() if p["state"] == "issue"),
        "n_fixed": sum(1 for p in PROCS.values() if p["state"] == "fixed"),
        "n_gap": sum(1 for p in PROCS.values() if p["state"] == "gap"),
        "n_out": sum(1 for p in PROCS.values() if p["state"] == "out"),
        "n_open": sum(1 for g in GAPS if g["state"] == "open"),
    }


def _subst():
    """`{{...}}` の差し込み表。値は文字列か、引数なしで呼べるもの。"""
    s = {k: str(v) for k, v in counts().items()}
    s["l0"] = esc(L0)
    s.update({k: v for k, v in MINUTES.items()})
    s.update({f"svg:{fid}": svg for fid in FIGS})          # svg:<図 ID>
    s["chain_matrix"] = chain_matrix
    s["ledger"] = ledger
    s["uncovered"] = uncovered
    s["rows:l2_sentences"] = _rows_l2_sentences
    s["rows:l2_pages"] = _rows_l2_pages
    s["rows:dup_matrix"] = _rows_dup_matrix
    s["rows:time_facts"] = _rows_time_facts
    s["rows:cross_l2"] = _rows_cross_l2
    return s


def section(name):
    """`src/sections/<name>.md` を読み、`{{...}}` を埋めた HTML を返す。

    ファイル形式は各 .md の先頭コメントに書いてある規約に従う。
    ブロック内の行は区切り文字なしで連結する（Python の文字列リテラルの
    暗黙連結と同じ挙動。外部化の前後で出力が 1 バイトも変わらないため）。
    """
    subst = _subst()
    lines = (SECTIONS / f"{name}.md").read_text(encoding="utf-8").split("\n")
    if lines and lines[0].startswith("<!--"):     # 先頭の規約コメントを落とす
        end = next(i for i, l in enumerate(lines) if l.rstrip().endswith("-->"))
        lines = lines[end + 1:]
    html = "".join(l for l in lines if l)          # 空行＝ブロック区切りも落ちる
    for key in sorted(subst, key=len, reverse=True):
        token = "{{" + key + "}}"
        if token in html:
            v = subst[key]
            html = html.replace(token, v(key[4:]) if key.startswith("svg:")
                                else (v() if callable(v) else v))
    if "{{" in html:
        raise SystemExit(f"[{name}.md] 未解決のプレースホルダ: "
                         + str(__import__("re").findall(r"\{\{[^}]*\}\}", html)))
    return html
