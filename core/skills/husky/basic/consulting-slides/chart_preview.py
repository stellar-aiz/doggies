"""chart_preview.py — PPTX のネイティブグラフを matplotlib で近似描画した画像に差し替えた「写し」を作る（検品の画像化用）

rhodopsin（旧名 pptx2img）はグラフ（graphicFrame）を描けない。LibreOffice の無い環境（Claude API ＋ Skills など）でも
グラフの枚を目で確かめられるよう、render の前に、グラフをその位置・大きさの画像に置き換えた写しを作る。
資料そのものは変えない（グラフはネイティブのまま）。

対応：棒（縦・横、集合・積み上げ・100%、ウォーターフォール＝見えない系列の積み上げ）、折れ線、散布図、円。
近似のため、色・データラベル・軸・目盛り線・凡例は主なものだけ。描けない種類は「グラフ（種類）」の箱にする。

  python chart_preview.py in.pptx out.pptx
"""
import io
import math
import os
import re
import sys

from lxml import etree

NS = {"c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
_HERE = os.path.dirname(os.path.abspath(__file__))
_FONT_DIR = os.path.join(_HERE, "fonts")
_MPL_READY = None


def _mpl():
    """matplotlib を用意（同梱の日本語フォントを登録）。無ければ None"""
    global _MPL_READY
    if _MPL_READY is not None:
        return _MPL_READY or None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
        fams = []
        for f in sorted(os.listdir(_FONT_DIR)) if os.path.isdir(_FONT_DIR) else []:
            if f.endswith((".otf", ".ttf")):
                font_manager.fontManager.addfont(os.path.join(_FONT_DIR, f))
                fams.append(font_manager.FontProperties(fname=os.path.join(_FONT_DIR, f)).get_name())
        fam = [f for f in dict.fromkeys(fams) if "CJK" in f] or ["DejaVu Sans"]
        plt.rcParams["font.family"] = fam + ["DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False
        _MPL_READY = plt
    except Exception:
        _MPL_READY = False
    return _MPL_READY or None


# ------------------------------------------------------------ 色・書式
def _theme_colors(prs):
    """テーマの配色（accent1…・dk1・lt1…）を {名前: 'RRGGBB'} で返す"""
    cols = {}
    try:
        master = prs.slide_masters[0]
        for rel in master.part.rels.values():
            if rel.reltype.endswith("/theme"):
                root = etree.fromstring(rel.target_part.blob)
                cs = root.find(".//a:clrScheme", NS)
                for el in cs:
                    nm = etree.QName(el).localname
                    v = el.find("a:srgbClr", NS)
                    s = el.find("a:sysClr", NS)
                    cols[nm] = v.get("val") if v is not None else (s.get("lastClr") if s is not None else None)
    except Exception:
        pass
    cols.setdefault("tx1", cols.get("dk1", "000000")); cols.setdefault("bg1", cols.get("lt1", "FFFFFF"))
    cols.setdefault("tx2", cols.get("dk2", "333333")); cols.setdefault("bg2", cols.get("lt2", "EEEEEE"))
    return cols


def _color(el, theme):
    """solidFill などの要素から '#RRGGBB'。noFill は 'none'、指定なしは None"""
    if el is None:
        return None
    if el.find("a:noFill", NS) is not None:
        return "none"
    sf = el.find("a:solidFill", NS) if etree.QName(el).localname != "solidFill" else el
    if sf is None:
        return None
    c = sf.find("a:srgbClr", NS)
    if c is not None:
        return "#" + c.get("val")
    c = sf.find("a:schemeClr", NS)
    if c is not None:
        v = theme.get(c.get("val"))
        return "#" + v if v else None
    return None


def _fmt(v, code):
    """Excel の表示形式（#,##0 / 0.0 / 0% / "億円" 付き）をおおまかに当てる"""
    if v is None:
        return ""
    code = (code or "General").split(";")[0]
    if code == "General":
        return f"{v:g}"
    pre, suf = "", ""
    m = re.match(r'^((?:"[^"]*"|\\.)*)(.*?)((?:"[^"]*"|\\.)*)$', code)
    if m:
        pre = re.sub(r'["\\]', "", m.group(1)); suf = re.sub(r'["\\]', "", m.group(3)); code = m.group(2)
    pct = "%" in code
    if pct:
        v = v * 100
    dec = len(code.split(".")[1].rstrip("%").replace("#", "0")) if "." in code else 0
    s = f"{v:,.{dec}f}" if "," in code else f"{v:.{dec}f}"
    return pre + s.replace("-", "−") + ("%" if pct else "") + suf


def _txpr(el, default=12):
    """txPr から（サイズpt, 太字, 色）"""
    if el is None:
        return default, False, None
    d = el.find(".//a:defRPr", NS)
    if d is None:
        return default, False, None
    sz = int(d.get("sz")) / 100 if d.get("sz") else default
    return sz, d.get("b") == "1", d


def _bool(el, tag):
    x = el.find("c:" + tag, NS) if el is not None else None
    if x is None:
        return None
    return x.get("val", "1") in ("1", "true")


# ------------------------------------------------------------ 系列の読み取り
def _series(ser, theme):
    """1系列の情報：名前・値・塗り・線・点ごとの塗り・ラベル"""
    def pts(path):
        c = ser.find(path, NS)
        out = {}
        if c is None:
            return [], 0
        cnt = c.find("c:ptCount", NS)
        n = int(cnt.get("val")) if cnt is not None else 0
        for p in c.findall("c:pt", NS):
            v = p.find("c:v", NS).text
            out[int(p.get("idx"))] = v
        n = max(n, (max(out) + 1) if out else 0)
        return [out.get(i) for i in range(n)], n

    name = "".join(t.text or "" for t in ser.findall("c:tx//c:v", NS)) or ""
    vals, n = pts("c:val//c:numCache")
    if not n:
        vals, n = pts("c:yVal//c:numCache")
    vals = [float(v) if v not in (None, "") else None for v in vals]
    xs, _ = pts("c:xVal//c:numCache")
    xs = [float(v) if v not in (None, "") else None for v in xs]
    cats, _ = pts("c:cat//c:strCache")
    if not cats:
        cats, _ = pts("c:cat//c:numCache")
    sp = ser.find("c:spPr", NS)
    fill = _color(sp, theme) if sp is not None else None
    ln = sp.find("a:ln", NS) if sp is not None else None
    lcol = _color(ln, theme) if ln is not None else None
    lw = int(ln.get("w")) / 12700 if ln is not None and ln.get("w") else 2.25
    dash = ln is not None and ln.find("a:prstDash", NS) is not None and ln.find("a:prstDash", NS).get("val") != "solid"
    pfill = {}
    for d in ser.findall("c:dPt", NS):
        i = int(d.find("c:idx", NS).get("val"))
        c = _color(d.find("c:spPr", NS), theme) if d.find("c:spPr", NS) is not None else None
        if c:
            pfill[i] = c
    mfill = _color(ser.find("c:marker/c:spPr", NS), theme) if ser.find("c:marker/c:spPr", NS) is not None else None
    mk = ser.find("c:marker/c:symbol", NS)
    marker = None if (mk is not None and mk.get("val") == "none") else "o"
    msz = ser.find("c:marker/c:size", NS)
    return dict(name=name, vals=vals, xs=xs, cats=cats, fill=fill, line=lcol, lw=lw, dash=dash, pfill=pfill,
                marker=marker, mfill=mfill, msize=int(msz.get("val")) if msz is not None else 5, dlbls=ser.find("c:dLbls", NS))


def _labels(ser, plot_dl, n, theme, default_pos):
    """点ごとのラベル {idx: (文字 or None=値, 位置, サイズ, 太字, 色)}"""
    out = {}
    base = ser["dlbls"] if ser["dlbls"] is not None else plot_dl
    show_all = bool(base is not None and _bool(base, "showVal") and not _bool(base, "delete"))
    fmt = base.find("c:numFmt", NS).get("formatCode") if base is not None and base.find("c:numFmt", NS) is not None else None
    pos = base.find("c:dLblPos", NS).get("val") if base is not None and base.find("c:dLblPos", NS) is not None else default_pos
    sz, b, d = _txpr(base.find("c:txPr", NS) if base is not None else None)
    col = _color(d, theme) if d is not None else None
    if show_all:
        for i in range(n):
            out[i] = (None, pos, sz, b, col, fmt)
    if ser["dlbls"] is not None:
        for dl in ser["dlbls"].findall("c:dLbl", NS):
            i = int(dl.find("c:idx", NS).get("val"))
            if _bool(dl, "delete"):
                out.pop(i, None); continue
            txt = "".join(t.text or "" for t in dl.findall("c:tx//a:t", NS)) or None
            p = dl.find("c:dLblPos", NS)
            s2, b2, d2 = _txpr(dl.find("c:txPr", NS), sz)
            f2 = dl.find("c:numFmt", NS)
            if txt is not None or _bool(dl, "showVal") is not False:
                out[i] = (txt, p.get("val") if p is not None else pos, s2, b2 or b, (_color(d2, theme) if d2 is not None else None) or col,
                          f2.get("formatCode") if f2 is not None else fmt)
    return out


# ------------------------------------------------------------ 描画
def _axes_style(ax, plot_area, theme, horizontal=False):
    cat = plot_area.find("c:catAx", NS) if plot_area.find("c:catAx", NS) is not None else plot_area.find("c:dateAx", NS)
    vals = plot_area.findall("c:valAx", NS)
    val = vals[-1] if vals else None
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    cat_del = _bool(cat, "delete") if cat is not None else True
    val_del = _bool(val, "delete") if val is not None else True
    cat_ax, val_ax = (ax.yaxis, ax.xaxis) if horizontal else (ax.xaxis, ax.yaxis)
    cat_sp, val_sp = (("left",), ("bottom",)) if horizontal else (("bottom",), ("left",))
    if cat is not None and not cat_del:
        sz, _, _ = _txpr(cat.find("c:txPr", NS))
        cat_ax.set_tick_params(labelsize=sz, length=0)
        ln = cat.find("c:spPr/a:ln", NS)
        c = _color(ln, theme) if ln is not None else None
        for s in cat_sp:
            ax.spines[s].set_color(c if c and c != "none" else "#8A97A1")
            ax.spines[s].set_visible(c != "none")
    else:
        cat_ax.set_ticks([])
        for s in cat_sp:
            ax.spines[s].set_visible(False)
    if val is not None and not val_del and (val.find("c:tickLblPos", NS) is None or val.find("c:tickLblPos", NS).get("val") != "none"):
        sz, _, _ = _txpr(val.find("c:txPr", NS))
        val_ax.set_tick_params(labelsize=sz, length=0, colors="#000000")
        nf = val.find("c:numFmt", NS)
        if nf is not None:
            import matplotlib.ticker as mt
            code = nf.get("formatCode")
            val_ax.set_major_formatter(mt.FuncFormatter(lambda v, _p: _fmt(v, code)))
    else:
        val_ax.set_ticks([])
    for s in val_sp:
        ax.spines[s].set_visible(False)
    if val is not None and val.find("c:majorGridlines", NS) is not None:
        ln = val.find("c:majorGridlines/c:spPr/a:ln", NS)
        c = _color(ln, theme) if ln is not None else None
        ax.grid(True, axis="x" if horizontal else "y", color=c if c and c != "none" else "#D9D9D9", linewidth=0.75)
        ax.set_axisbelow(True)
    sc = val.find("c:scaling", NS) if val is not None else None
    lim = [None, None]
    if sc is not None:
        mn, mx = sc.find("c:min", NS), sc.find("c:max", NS)
        lim = [float(mn.get("val")) if mn is not None else None, float(mx.get("val")) if mx is not None else None]
    return lim


def _put(ax, x, y, s, size, bold, color, ha="center", va="bottom", dx=0, dy=0):
    ax.annotate(s, (x, y), xytext=(dx, dy), textcoords="offset points", ha=ha, va=va, fontsize=size,
                fontweight="bold" if bold else "normal", color=color or "#000000", annotation_clip=False)


def _bar(ax, plot, pa, theme):
    horizontal = plot.find("c:barDir", NS).get("val") == "bar"
    grouping = (plot.find("c:grouping", NS).get("val") if plot.find("c:grouping", NS) is not None else "clustered")
    stacked = grouping in ("stacked", "percentStacked")
    gap = int(plot.find("c:gapWidth", NS).get("val")) if plot.find("c:gapWidth", NS) is not None else 150
    sers = [_series(s, theme) for s in plot.findall("c:ser", NS)]
    if not sers:
        return
    n = max(len(s["vals"]) for s in sers)
    cats = next((s["cats"] for s in sers if s["cats"]), [str(i + 1) for i in range(n)])
    if grouping == "percentStacked":
        tot = [sum(abs(s["vals"][i] or 0) for s in sers if i < len(s["vals"])) or 1 for i in range(n)]
        for s in sers:
            s["orig"] = list(s["vals"])
            s["vals"] = [(v or 0) / tot[i] for i, v in enumerate(s["vals"])]
    group_w = 1 / (1 + gap / 100)
    bw = group_w if stacked else group_w / len(sers)
    pos_base, neg_base = [0.0] * n, [0.0] * n
    plot_dl = plot.find("c:dLbls", NS)
    order = list(range(n))
    xs = list(range(n))
    if horizontal:
        xs = [n - 1 - i for i in order]   # PowerPoint の横棒は下から並ぶが、slide_kit は逆順で入れる前提なので上から
        rev = pa.find("c:catAx/c:scaling/c:orientation", NS)
        if rev is not None and rev.get("val") == "maxMin":
            xs = list(range(n))
            xs = [n - 1 - i for i in xs]
        else:
            xs = list(range(n))
    labels = []
    for k, s in enumerate(sers):
        for i in range(n):
            v = s["vals"][i] if i < len(s["vals"]) else None
            if v is None:
                continue
            c = s["pfill"].get(i, s["fill"])
            if stacked:
                b = pos_base[i] if v >= 0 else neg_base[i]
                center = xs[i]
            else:
                b = 0
                center = xs[i] - group_w / 2 + bw * (k + 0.5)
            if c != "none":
                kw = dict(color=c or "#051C2A", edgecolor="none")
                if horizontal:
                    ax.barh(center, v, bw * 0.98, left=b, **kw)
                else:
                    ax.bar(center, v, bw * 0.98, bottom=b, **kw)
            labels.append((k, i, center, b, v))
            if stacked:
                if v >= 0:
                    pos_base[i] += v
                else:
                    neg_base[i] += v
    default = "ctr" if stacked else "outEnd"
    for k, s in enumerate(sers):
        lab = _labels(s, plot_dl, n, theme, default)
        for (kk, i, center, b, v) in labels:
            if kk != k or i not in lab:
                continue
            txt, pos, sz, bold, col, fmt = lab[i]
            ov = s.get("orig", s["vals"])[i] if i < len(s.get("orig", s["vals"])) else v
            txt = txt if txt is not None else _fmt(ov, fmt)
            end = b + v
            if pos == "inBase":
                at, va = b, ("bottom" if v >= 0 else "top")
            elif pos == "ctr":
                at, va = b + v / 2, "center"
            elif pos == "inEnd":
                at, va = end, ("top" if v >= 0 else "bottom")
            else:
                at, va = end, ("bottom" if v >= 0 else "top")
            if horizontal:
                ha = "left" if va == "bottom" else ("right" if va == "top" else "center")
                _put(ax, at, center, txt, sz, bold, col, ha=ha, va="center", dx=3 if ha == "left" else (-3 if ha == "right" else 0))
            else:
                _put(ax, center, at, txt, sz, bold, col, va=va, dy=2 if va == "bottom" else (-2 if va == "top" else 0))
    if horizontal:
        ax.set_yticks(xs); ax.set_yticklabels(cats[:n]); ax.set_ylim(-0.6, n - 0.4)
    else:
        ax.set_xticks(xs); ax.set_xticklabels(cats[:n]); ax.set_xlim(-0.6, n - 0.4)
    ax.axhline(0, color="#8A97A1", linewidth=0.75) if not horizontal else ax.axvline(0, color="#8A97A1", linewidth=0.75)
    return horizontal, sers


def _line(ax, plot, pa, theme):
    sers = [_series(s, theme) for s in plot.findall("c:ser", NS)]
    if not sers:
        return False, sers
    n = max(len(s["vals"]) for s in sers)
    cats = next((s["cats"] for s in sers if s["cats"]), [str(i + 1) for i in range(n)])
    plot_dl = plot.find("c:dLbls", NS)
    for s in sers:
        c = s["line"] if s["line"] and s["line"] != "none" else (s["fill"] or "#051C2A")
        xs = [i for i, v in enumerate(s["vals"]) if v is not None]
        ys = [v for v in s["vals"] if v is not None]
        ax.plot(xs, ys, color=c, linewidth=s["lw"], linestyle="--" if s["dash"] else "-",
                marker=s["marker"], markersize=s["msize"] * 0.8, label=s["name"])
        for i, (txt, pos, sz, bold, col, fmt) in _labels(s, plot_dl, n, theme, "r").items():
            if i >= len(s["vals"]) or s["vals"][i] is None:
                continue
            t = txt if txt is not None else _fmt(s["vals"][i], fmt)
            if pos in ("r",):
                _put(ax, i, s["vals"][i], t, sz, bold, col or c, ha="left", va="center", dx=5)
            elif pos in ("b",):
                _put(ax, i, s["vals"][i], t, sz, bold, col or c, va="top", dy=-5)
            elif pos in ("l",):
                _put(ax, i, s["vals"][i], t, sz, bold, col or c, ha="right", va="center", dx=-5)
            else:
                _put(ax, i, s["vals"][i], t, sz, bold, col or c, va="bottom", dy=5)
    ax.set_xticks(range(n)); ax.set_xticklabels(cats[:n]); ax.set_xlim(-0.4, n - 0.6 + 0.2)
    return False, sers


def _scatter(ax, plot, pa, theme):
    sers = [_series(s, theme) for s in plot.findall("c:ser", NS)]
    for s in sers:
        c = next((v for v in (s["mfill"], s["fill"], s["line"]) if v and v != "none"), "#051C2A")
        xs = s["xs"] or list(range(len(s["vals"])))
        pts = [(x, y) for x, y in zip(xs, s["vals"]) if x is not None and y is not None]
        if pts:
            ax.scatter([p[0] for p in pts], [p[1] for p in pts], color=c, s=(s["msize"] * 1.6) ** 2, label=s["name"], zorder=3)
    for v in pa.findall("c:valAx", NS):   # 散布図は横軸も値の軸。目盛りの範囲をそのまま当てる
        sc = v.find("c:scaling", NS)
        mn, mx = (sc.find("c:min", NS), sc.find("c:max", NS)) if sc is not None else (None, None)
        pos = v.find("c:axPos", NS).get("val") if v.find("c:axPos", NS) is not None else "l"
        if pos in ("b", "t") and (mn is not None or mx is not None):
            ax.set_xlim(float(mn.get("val")) if mn is not None else None, float(mx.get("val")) if mx is not None else None)
    return False, sers


def _pie(ax, plot, theme):
    sers = [_series(s, theme) for s in plot.findall("c:ser", NS)]
    if not sers:
        return
    s = sers[0]
    vals = [v or 0 for v in s["vals"]]
    cols = [s["pfill"].get(i) or None for i in range(len(vals))]
    ax.pie(vals, colors=[c if c and c != "none" else None for c in cols] if any(cols) else None, labels=s["cats"] or None,
           startangle=90, counterclock=False, wedgeprops=dict(width=0.45) if etree.QName(plot).localname == "doughnutChart" else None)
    ax.set_aspect("equal")


def render_chart_png(chart_part_blob, w_in, h_in, theme, dpi=150):
    """チャートの XML から PNG のバイト列を作る。描けない種類は None"""
    plt = _mpl()
    if plt is None:
        return None
    root = etree.fromstring(chart_part_blob)
    pa = root.find(".//c:plotArea", NS)
    if pa is None:
        return None
    fig = plt.figure(figsize=(max(w_in, 0.5), max(h_in, 0.5)), dpi=dpi)
    fig.patch.set_alpha(0)
    ax = fig.add_axes([0.08, 0.12, 0.88, 0.84])
    ax.patch.set_alpha(0)
    kinds = [etree.QName(el).localname for el in pa]
    drawn, horizontal, sers_all = False, False, []
    for el in pa:
        k = etree.QName(el).localname
        if k in ("barChart", "bar3DChart"):
            r = _bar(ax, el, pa, theme)
            if r:
                horizontal, s_ = r; sers_all += s_; drawn = True
        elif k in ("lineChart", "line3DChart"):
            _, s_ = _line(ax, el, pa, theme); sers_all += s_; drawn = True
        elif k in ("scatterChart", "bubbleChart"):
            _, s_ = _scatter(ax, el, pa, theme); sers_all += s_; drawn = True
        elif k in ("pieChart", "doughnutChart", "pie3DChart"):
            _pie(ax, el, theme); drawn = "pie"
    if not drawn:
        plt.close(fig)
        return None
    if horizontal:   # 横棒は項目名の長さぶん左を空ける（日本語は1字＝1em）
        labs = [t.get_text() for t in ax.get_yticklabels()]
        em = max((sum(1 if ord(ch) > 0x2E80 else 0.55 for ch in t) for t in labs), default=0)
        sz = (ax.get_yticklabels()[0].get_fontsize() if labs else 12) / 72
        left = min(0.45, (em * sz + 0.35) / max(w_in, 0.5))
        ax.set_position([left, 0.06, 0.96 - left, 0.9])
    if drawn != "pie":
        lim = _axes_style(ax, pa, theme, horizontal)
        get, put = (ax.get_xlim, ax.set_xlim) if horizontal else (ax.get_ylim, ax.set_ylim)
        if drawn is True and not any(etree.QName(el).localname.startswith("scatter") for el in pa):
            lo, hi = get()
            vals = [v for s in sers_all for v in s["vals"] if v is not None]
            if vals and min(vals) >= 0 and lim[0] is None:   # PowerPoint の自動目盛りは、正の値だけなら 0 から始まる
                lo = 0
            span = (hi - lo) or 1
            put(lim[0] if lim[0] is not None else lo, lim[1] if lim[1] is not None else hi + span * 0.08)
    leg = root.find(".//c:chart/c:legend", NS)
    if leg is not None and drawn != "pie":
        posn = leg.find("c:legendPos", NS)
        p = posn.get("val") if posn is not None else "r"
        sz, _, _ = _txpr(leg.find("c:txPr", NS))
        loc = {"t": "upper center", "b": "lower center", "l": "center left", "r": "center right", "tr": "upper right"}.get(p, "upper right")
        handles, labs = ax.get_legend_handles_labels()
        if not handles:
            import matplotlib.patches as mpatches
            handles = [mpatches.Patch(color=s["fill"] if s["fill"] and s["fill"] != "none" else "#8A97A1") for s in sers_all
                       if s["fill"] != "none"]
            labs = [s["name"] for s in sers_all if s["fill"] != "none"]
        ax.legend(handles, labs, loc=loc, fontsize=sz, frameon=False, ncol=len(labs) if p in ("t", "b") else 1,
                  bbox_to_anchor=(0.5, 1.08) if p == "t" else None)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, transparent=True)
    plt.close(fig)
    return buf.getvalue()


def make_preview(src, dst):
    """src のグラフを画像に差し替えた写しを dst に保存。返り値：{枚番号: [描けなかったグラフの種類…]}, 差し替えた数"""
    from pptx import Presentation
    from pptx.util import Emu
    prs = Presentation(src)
    theme = _theme_colors(prs)
    failed, done = {}, 0
    for i, slide in enumerate(prs.slides, 1):
        for shp in list(slide.shapes):
            if not getattr(shp, "has_chart", False) or not shp.has_chart:
                continue
            png = None
            try:
                png = render_chart_png(shp.chart.part.blob, Emu(shp.width).inches, Emu(shp.height).inches, theme)
            except Exception as e:  # 1つのグラフの失敗で全体を止めない
                png = None
                failed.setdefault(i, []).append(f"グラフ（{type(e).__name__}）")
            if png is None:
                failed.setdefault(i, []).append("グラフ")
                continue
            pic = slide.shapes.add_picture(io.BytesIO(png), shp.left, shp.top, shp.width, shp.height)
            gf = shp._element
            gf.addprevious(pic._element)
            gf.getparent().remove(gf)
            done += 1
    prs.save(dst)
    return failed, done


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    f, d = make_preview(sys.argv[1], sys.argv[2])
    print(f"グラフを画像に差し替え：{d}個", ("／描けなかった：" + str(f)) if f else "")
