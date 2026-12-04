"""p4_quant — カテゴリ4「定量・程度の表現」
ケースは全スライド共通：中堅の消費財（ホームケア・パーソナルケア）メーカー「当社」（売上約2,600〜3,900億円規模の
架空企業）と、競合X・Y・Z など。数値はすべて架空（型の説明用）。
グラフはネイティブ（bar_chart / line_chart / scatter_chart / waterfall）で作り、プロットエリアを手動レイアウトに固定して
図形（ラベル・ピル・平均線・強調枠）の位置を値から計算して重ねる。面積チャート（マリメッコ・プロフィットプール）は図形で描く。"""
import sys; sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..'))
import math
import random
from slide_kit import *

CAT = "定量・程度の表現"
SRC = "出所：架空のデータ（型の説明用）"

PATTERNS = [
    {"id": "4-1", "name": "バーチャート（積み上げ縦棒＋CAGR）", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-1-2", "name": "ROICツリー", "category": CAT,
     "layout": "message_only", },
    {"id": "4-2", "name": "100%チャート", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-3", "name": "ウォーターフォール", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-3-2", "name": "パレート／ABC分析", "category": CAT,
     "layout": "body", },
    {"id": "4-4", "name": "ラインチャート", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-5", "name": "散布図", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-5-2", "name": "散布図2：時系列（バブルの移動）", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-6", "name": "インパクトと実現可能性", "category": CAT,
     "layout": "message_only", },
    {"id": "4-7", "name": "POI（施策のポートフォリオ）", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-8", "name": "競合ポジショニングマップ", "category": CAT,
     "layout": "chart_insight", },
    {"id": "4-9", "name": "マリメッコ（面積チャート）", "category": CAT,
     "layout": "body", },
]
_P = {p["id"]: p for p in PATTERNS}

MSG = {
    "4-1": "当社の売上は2030年に3,140億円へ伸び、増分の半分を年14%で伸びる東南アジアが生む",
    "4-1-2": "ROICが競合Xより3.6pt低い主因は販売費率の高さにあり、投下資本回転率はほぼ同水準である",
    "4-2": "当社は子育て世帯でシェア31%と首位だが、単身と70代以上では15%以下にとどまっている",
    "4-3": "売上は110億円増えたが、為替の追い風35億円を除く実力値は75億円で、新商品頼みの構図である",
    "4-3-2": "売上の82%を上位6品目が占める一方、下位6品目は計18%にとどまり、品揃えを絞り込む余地がある",
    "4-4": "当社の営業利益率は9年で5pt改善して8.3%に達し、2023年に競合Xを抜いて首位に立った",
    "4-5": "小口なのに取引コストが高い顧客が{n}社あり、売上の{share}%に対してコストの{cshare}%を占めている",
    "4-5-2": "スキンケアとペットケアが高成長・高収益の位置へ移り、衣料用洗剤に次ぐ第2の柱に育った",
    "4-6": "インパクトと実現性がともに高い施策に先行着手し、2年で営業利益＋45億円を狙う",
    "4-7": "施策の7割が3年以内に効果の出る案件に集中し、新領域の施策はいずれも効果が見積もれていない",
    "4-9": "当社は柔軟剤でシェア45%と首位だが、最大市場の衣料用洗剤で競合Xに5pt劣り、総合では2位にとどまる",
    "4-8": "主要7社は中価格・汎用の領域に集中しており、高価格×専門特化の領域が空白地帯として残っている",
}

MAPPING = "【マッピングの型（4-5・4-6・4-7・4-8 は仲間）】対象を2つの軸の上に置いて（マッピングして）、どこに集まり、どこが空いているかを見せる型。置くものと問いで使い分ける：施策の優先順位を決める→4-6 インパクトと実現可能性／施策の束の偏りを診断する→4-7 POI／競合の密集と空白地帯を示す→4-8 競合ポジショニングマップ／多数の数値データの関係・外れ値を見る→4-5 散布図。作り方は共通：①軸は意思決定に効く観点で選び、定義を軸名か脚注に書く ②点の置き方の根拠（指数・評価基準）を脚注に書く ③注目する領域を1か所だけ塗るか枠で囲む ④「だから何をするか」を示唆に書く"



def _notes(pid, extra=None):
    """ノートは 05b_pattern_details.md から作る（解説の正本は05b。ここに文章を書かない）"""
    return pattern_notes(pid, MSG[pid])


def _add(deck, pid, layout, message=None, **kw):
    p = _P[pid]
    if message:
        MSG[pid] = message
    return deck.add(layout, tracker=f"型 {pid}｜{CAT}｜{p['name']}", message=MSG[pid], notes=_notes(pid),
                    source=kw.pop("source", SRC), **kw)


# ============================================================ helpers（チャートの位置を固定して図形を重ねる）
def _el(tag, **attrs):
    e = etree.Element(qn(tag))
    for k, v in attrs.items():
        e.set(k, str(v))
    return e


def _plot_at(ch, frame, inner):
    """プロットエリア（軸の内側）を絶対座標 inner=(x,y,w,h) に固定する。frame はチャート枠 (x,y,w,h)"""
    fx, fy, fw, fh = frame
    ix, iy, iw, ih = inner
    pa = ch._chartSpace.chart.plotArea
    old = pa.find(qn("c:layout"))
    if old is not None:
        pa.remove(old)
    lay = _el("c:layout")
    ml = _el("c:manualLayout")
    lay.append(ml)
    for tag, val in (("c:layoutTarget", "inner"), ("c:xMode", "edge"), ("c:yMode", "edge"),
                     ("c:x", f"{(ix - fx) / fw:.5f}"), ("c:y", f"{(iy - fy) / fh:.5f}"),
                     ("c:w", f"{iw / fw:.5f}"), ("c:h", f"{ih / fh:.5f}")):
        ml.append(_el(tag, val=val))
    pa.insert(0, lay)


def _transparent(ch):
    """チャート背景・プロット背景を透明に（下の図形を透かす／重ね合わせ用）"""
    cs = ch._chartSpace
    for parent, before in ((cs, cs.find(qn("c:txPr"))), (cs.chart.plotArea, None)):
        old = parent.find(qn("c:spPr"))
        if old is not None:
            parent.remove(old)
        sp = _el("c:spPr")
        sp.append(_el("a:noFill"))
        ln = _el("a:ln")
        ln.append(_el("a:noFill"))
        sp.append(ln)
        if before is not None:
            before.addprevious(sp)
        else:
            ext = parent.find(qn("c:extLst"))
            if ext is not None:
                ext.addprevious(sp)
            else:
                parent.append(sp)


def _scale(ax, mn, mx, unit=None):
    ax.minimum_scale = mn
    ax.maximum_scale = mx
    if unit:
        ax.major_unit = unit


def _hide_cat(ax):
    ax.tick_label_position = XL_TICK_LABEL_POSITION.NONE
    ax.format.line.fill.background()


def _between(ch):
    """折れ線の点をカテゴリの中央に置く（棒グラフと重ねるため）"""
    for va in ch._chartSpace.chart.plotArea.findall(qn("c:valAx")):
        for e in va.findall(qn("c:crossBetween")):
            va.remove(e)
        anchor = va.find(qn("c:crosses"))
        if anchor is None:
            anchor = va.find(qn("c:crossesAt"))
        if anchor is None:
            anchor = va.find(qn("c:crossAx"))
        anchor.addnext(_el("c:crossBetween", val="between"))


def _flat_cats(ch):
    """カテゴリ軸ラベルを回転させず、1つ飛ばしにもしない"""
    ax = ch._chartSpace.chart.plotArea.find(qn("c:catAx"))
    txPr = ax.find(qn("c:txPr"))
    if txPr is not None:
        bp = txPr.find(qn("a:bodyPr"))
        bp.set("rot", "0")
        bp.set("vert", "horz")
    for e in ax.findall(qn("c:tickLblSkip")):
        ax.remove(e)
    sk = _el("c:tickLblSkip", val=1)
    nm = ax.find(qn("c:noMultiLvlLbl"))
    if nm is not None:
        nm.addprevious(sk)
    else:
        ax.append(sk)


def _hide_label(sr, idx):
    """系列の特定の点のデータラベルを消す"""
    dls = sr._element.find(qn("c:dLbls"))
    if dls is None:
        return
    for d in dls.findall(qn("c:dLbl")):
        i = d.find(qn("c:idx"))
        if i is not None and i.get("val") == str(idx):
            dls.remove(d)
    d = _el("c:dLbl")
    d.append(_el("c:idx", val=idx))
    d.append(_el("c:delete", val=1))
    dls.insert(0, d)


def _ser_lines(ch, color="rule"):
    """積み上げ棒の系列線（時点間の各系列をつなぐ細線）"""
    bc = ch._chartSpace.chart.plotArea.find(qn("c:barChart"))
    sl = _el("c:serLines")
    sp = _el("c:spPr")
    ln = _el("a:ln", w=6350)
    sf = _el("a:solidFill")
    sf.append(_el("a:srgbClr", val=PALETTE[color]))
    ln.append(sf)
    sp.append(ln)
    sl.append(sp)
    bc.find(qn("c:axId")).addprevious(sl)


def _label_color(sr, color):
    sr.data_labels.font.color.rgb = rgb(color)


def _rich_label_color(ch, color, size=12, bolds=None):
    """テキスト指定のデータラベル（リッチテキスト）の文字色を run に直接入れる（LibreOffice でも色が出るように）。
    color は色名、または系列ごとの色名リスト。bolds は系列ごとの太字指定"""
    for si, sr in enumerate(ch.plots[0].series):
        col = color[si] if isinstance(color, (list, tuple)) else color
        dls = sr._element.find(qn("c:dLbls"))
        if dls is None:
            continue
        for d in dls.findall(qn("c:dLbl")):
            for r in d.iter(qn("a:r")):
                rPr = r.find(qn("a:rPr"))
                if rPr is None:
                    rPr = _el("a:rPr")
                    r.insert(0, rPr)
                rPr.set("sz", str(size * 100))
                if bolds is not None:
                    rPr.set("b", "1" if bolds[si] else "0")
                for e in list(rPr):
                    rPr.remove(e)
                sf = _el("a:solidFill")
                sf.append(_el("a:srgbClr", val=PALETTE[col]))
                rPr.append(sf)


def _pill(s, cx, cy, content, fill="bg_hi", color="base", w=0.8, h=0.28, size=12, bold=True):
    b = box(s, cx - w / 2, cy - h / 2, w, h, content, fill=fill, color=color, size=size, bold=bold, shape="round",
            inset=0.02)
    b.adjustments[0] = 0.5
    return b


def _spread(targets, gap, lo=-1e9, hi=1e9):
    """上から順に並ぶラベル位置 targets を、最小間隔 gap を保ちつつなるべく元の位置に置く"""
    ys = []
    for t in targets:
        ys.append(max(t, lo) if not ys else max(t, ys[-1] + gap))
    if ys and ys[-1] > hi:
        ys[-1] = hi
        for i in range(len(ys) - 2, -1, -1):
            ys[i] = min(ys[i], ys[i + 1] - gap)
    return ys


def _vlabel(s, x, y, w, h, label, size=12, color="note", bold=False):
    """縦書き風の軸ラベル（1文字ずつ改行）"""
    return text(s, x, y, w, h, list(label), size=size, color=color, bold=bold, align="c", anchor="m")


def _implication(s, items):
    s.fill("implication_head", "示唆")
    s.fill("implication_body", [(t, 1) if isinstance(t, str) else t for t in items])


# ============================================================ build
def build(deck):
    _p4_1(deck)
    _p4_1_2(deck)
    _p4_2(deck)
    _p4_3(deck)
    _p4_3_2(deck)
    _p4_4(deck)
    _p4_5(deck)
    _p4_5_2(deck)
    _p4_6(deck)
    _p4_7(deck)
    _p4_8(deck)
    _p4_9(deck)


# ------------------------------------------------------------ 4-1 バーチャート
def _p4_1(deck):
    s = _add(deck, "4-1", "chart_insight",
             chart_title="当社の地域別売上高の推移、2020-30年", unit="単位：億円")
    zx, zy, zw, zh = s.zone("content")
    years = ["2020", "2025", "2030E"]
    regions = ["国内", "北米", "欧州", "中国", "東南アジア", "その他"]
    data = {"国内": [1200, 1250, 1280], "北米": [300, 380, 480], "欧州": [220, 240, 250],
            "中国": [250, 330, 420], "東南アジア": [150, 300, 580], "その他": [80, 100, 130]}
    cols = ["base", "note", "other", "equal", "emph", "rule"]
    lab = ["white", "white", "white", "text", "white", "text"]
    frame = (zx, zy, 6.1, zh)
    inner = (zx + 0.05, zy + 0.4, 5.45, 3.25)
    vmax = 3300
    ch = bar_chart(s, *frame, years, data, stacked=True, colors=cols, legend=False, gap=60, size=12)
    _plot_at(ch, frame, inner)
    _scale(ch.value_axis, 0, vmax)
    _ser_lines(ch)
    for i, sr in enumerate(ch.plots[0].series):
        _label_color(sr, lab[i])
        for j, v in enumerate(data[regions[i]]):
            if v < 200:
                _hide_label(sr, j)
    px, py, pw, ph = inner
    band = pw / 3
    bw = band / 1.6
    yv = lambda v: py + ph * (1 - v / vmax)
    totals = [sum(data[r][j] for r in regions) for j in range(3)]
    for j, t in enumerate(totals):
        cx = px + band * (j + 0.5)
        text(s, cx - 0.6, yv(t) - 0.3, 1.2, 0.26, f"{t:,}", size=12, bold=True, align="c", anchor="b")
    # 右：系列名＋CAGR（2030E の棒の区画に合わせて上から並べる）
    cum, centers = 0, []
    for r in regions:
        v = data[r][2]
        centers.append(yv(cum + v / 2))
        cum += v
    order = list(range(len(regions)))[::-1]  # 上（その他）から下（国内）へ
    ytot = yv(totals[2]) - 0.17
    ys = _spread([ytot] + [centers[i] for i in order], 0.36, hi=py + ph - 0.18)
    bar_r = px + band * 2.5 + bw / 2
    lx, pill_cx = frame[0] + frame[2] + 0.12, zx + zw - 0.45
    col_header(s, pill_cx - 0.5, 1.6, 1.0, "CAGR", rule=True, size=12)
    text(s, pill_cx - 0.5, 1.93, 1.0, 0.24, "2025-30年", size=12, color="note", align="c")
    ct = (totals[2] / totals[1]) ** 0.2 - 1
    text(s, lx, ys[0] - 0.14, 1.1, 0.28, "合計", size=12, bold=True, anchor="m")
    _pill(s, pill_cx, ys[0], f"{ct * 100:.1f}%", fill="base", color="white", w=0.82)
    for k, i in enumerate(order):
        yy = ys[k + 1]
        line(s, bar_r + 0.03, centers[i], lx - 0.05, yy, color="other", w=0.5)
        hi_ = regions[i] == "東南アジア"
        text(s, lx, yy - 0.14, 1.1, 0.28, regions[i], size=12, anchor="m", bold=hi_, color="emph" if hi_ else "text")
        c = (data[regions[i]][2] / data[regions[i]][1]) ** 0.2 - 1
        _pill(s, pill_cx, yy, f"{c * 100:.1f}%", fill="emph" if hi_ else "bg_hi", color="white" if hi_ else "base",
              w=0.82)
    ov25 = 1 - data["国内"][1] / totals[1]
    ov30 = 1 - data["国内"][2] / totals[2]
    inc = totals[2] - totals[1]
    sea = data["東南アジア"][2] - data["東南アジア"][1]
    _implication(s, [f"2030年の海外比率は{ov30 * 100:.0f}%と、2025年の{ov25 * 100:.0f}%から上昇する",
                     f"2025-30年の増分{inc:,}億円のうち、東南アジアが{sea:,}億円（{sea / inc * 100:.0f}%）を占める",
                     "国内は年0.5%とほぼ横ばいのため、成長投資は東南アジアの販路と生産能力に集中すべきである"])
    s.fill("footnote", "1. 2030年は中期計画ベースの見通し。CAGR は2025→2030年の年平均成長率")


# ------------------------------------------------------------ 4-1-2 ROICツリー
def _mini(s, x, y, w, h, vals, fmt="0.0", cats=("当社", "競合X", "競合Y"), vmax=None):
    """ノード内の小さな3社比較（横棒を図形で描く：行の高さに正確に合わせるため）。当社=base、競合=gray"""
    n = len(vals)
    lab_w, val_w = 0.62, 0.45
    bar_x = x + lab_w
    bar_w = w - lab_w - val_w
    vmax = vmax or max(vals)
    rh = h / n
    bh = min(0.2, rh * 0.62)
    vline(s, bar_x, y + 0.02, h - 0.04, color="rule")
    for j, v in enumerate(vals):
        cy = y + j * rh + rh / 2
        text(s, x, cy - 0.12, lab_w - 0.06, 0.24, cats[j], size=11, color="text", align="r", anchor="m")
        bw = max(0.02, bar_w * v / vmax)
        box(s, bar_x, cy - bh / 2, bw, bh, "", fill="base" if j == 0 else "other")
        lab = f"{v:.2f}" if fmt == "0.00" else f"{v:.1f}"
        text(s, bar_x + bw + 0.05, cy - 0.12, val_w, 0.24, lab, size=11, color="text", anchor="m")


def _p4_1_2(deck):
    s = _add(deck, "4-1-2", "message_only")
    # 値（当社, 競合X, 競合Y）
    roic = (6.2, 9.8, 8.1)
    om = (5.0, 8.0, 6.5)
    tv = (1.24, 1.22, 1.25)
    leaves_m = [("売上原価率", "%、対売上高", (58.0, 57.5, 58.5), "0.0"),
                ("販売費率", "%、物流費・販促費", (25.0, 21.5, 22.5), "0.0"),
                ("一般管理費率", "%、対売上高", (12.0, 13.0, 12.5), "0.0")]
    leaves_t = [("運転資本回転率", "回、売上高÷運転資本", (4.0, 3.4, 4.1), "0.0"),
                ("固定資産回転率", "回、売上高÷固定資産", (1.8, 1.9, 1.8), "0.0")]
    L2x, L2w, lh, lg, gg = 8.25, MR - 8.25, 0.8, 0.08, 0.22
    top = 1.72
    ly = []
    yy = top
    for k in range(3):
        ly.append(yy); yy += lh + lg
    yy += gg - lg
    for k in range(2):
        ly.append(yy); yy += lh + lg
    g1 = (ly[0] + ly[2] + lh) / 2
    g2 = (ly[3] + ly[4] + lh) / 2
    L1x, L1w, L1h = 4.2, 3.35, 1.45
    L0x, L0w, L0h = ML, 3.0, 1.9
    c0 = (g1 + g2) / 2

    def node(x, y, w, h, title, unit, vals, fmt, chart_w=None, hl=False, note=None):
        cont = [(title, 0, {"bold": True, "color": "base"}), (unit, 0, {"color": "note"})]
        if note:
            cont.append((note, 0, {"bold": True, "color": "emph"}))
        box(s, x, y, w, h, cont, fill="white", color="text", size=12, align="l", anchor="t" if chart_w is None else "m",
            line="emph" if hl else "base", line_w=1.75 if hl else 0.75, inset=0.1)
        if chart_w is None:   # 見出しが上、チャートが下
            _mini(s, x + 0.1, y + 0.62, w - 0.2, h - 0.7, vals, fmt)
        else:                 # 見出しが左、チャートが右
            _mini(s, x + w - chart_w - 0.08, y + 0.04, chart_w, h - 0.08, vals, fmt)

    node(L0x, c0 - L0h / 2, L0w, L0h, "ROIC", "%、税引前", roic, "0.0")
    node(L1x, g1 - L1h / 2, L1w, L1h, "営業利益率", "%、対売上高", om, "0.0")
    node(L1x, g2 - L1h / 2, L1w, L1h, "投下資本回転率", "回、売上高÷投下資本", tv, "0.00")
    for k, (t, u, v, f) in enumerate(leaves_m + leaves_t):
        hl = t == "販売費率"
        node(L2x, ly[k], L2w, lh, t, u, v, f, chart_w=2.45, hl=hl, note="競合X比 +3.5pt" if hl else None)
    # ツリーの線
    mx0 = (L0x + L0w + L1x) / 2
    line(s, L0x + L0w, c0, mx0, c0, color="note")
    line(s, mx0, g1, mx0, g2, color="note")
    for g in (g1, g2):
        line(s, mx0, g, L1x, g, color="note")
    circle_arrow(s, mx0, c0, d=0.3, kind="x")
    mx1 = (L1x + L1w + L2x) / 2
    for g, idx in ((g1, [0, 1, 2]), (g2, [3, 4])):
        line(s, L1x + L1w, g, mx1, g, color="note")
        line(s, mx1, ly[idx[0]] + lh / 2, mx1, ly[idx[-1]] + lh / 2, color="note")
        for k in idx:
            line(s, mx1, ly[k] + lh / 2, L2x, ly[k] + lh / 2, color="note")
    s.fill("footnote", "1. ROIC＝営業利益率×投下資本回転率（税引前の簡易版）。営業利益率＝100%−売上原価率−販売費率−一般管理費率")


# ------------------------------------------------------------ 4-2 100%チャート
def _p4_2(deck):
    s = _add(deck, "4-2", "chart_insight",
             chart_title="顧客セグメント別のブランドシェア（金額ベース）、2025年度", unit="単位：%")
    zx, zy, zw, zh = s.zone("content")
    segs = [("単身（20-30代）", 380, [12, 30, 22, 18, 18]),
            ("夫婦のみ世帯", 520, [18, 28, 20, 16, 18]),
            ("子育て世帯", 860, [31, 24, 18, 12, 15]),
            ("50-60代", 640, [24, 22, 24, 14, 16]),
            ("70代以上", 420, [15, 20, 30, 17, 18])]
    brands = ["当社", "競合X", "競合Y", "競合Z", "その他"]
    tot = sum(sg[1] for sg in segs)
    avg = [sum(sg[1] * sg[2][k] for sg in segs) / tot for k in range(5)]
    avg_r = [round(a) for a in avg]
    avg_r[-1] += 100 - sum(avg_r)
    rows = segs + [("全体平均", tot, avg_r)]
    cats = [r[0] for r in rows]
    series = {b: [r[2][k] for r in rows] for k, b in enumerate(brands)}
    cols = ["base", "emph2", "equal", "other", "bg_soft"]
    lx, lw = zx, 1.65
    bx, bw_ = zx + 1.75, 4.55
    rx = bx + bw_ + 0.12
    top, bottom = zy + 0.4, zy + zh - 0.05
    frame = (bx, top, bw_, bottom - top)
    ch = bar_chart(s, *frame, cats, series, horizontal=True, percent=True, colors=cols, legend=False, gap=75,
                   number_format='0', size=12)
    _plot_at(ch, frame, frame)
    _hide_cat(ch.category_axis)
    _transparent(ch)
    band = (bottom - top) / len(rows)
    # 系列名（1本目の棒の上）
    cum = 0
    for k, b in enumerate(brands):
        v = rows[0][2][k]
        cx = bx + bw_ * (cum + v / 2) / 100
        text(s, cx - 0.5, zy + 0.05, 1.0, 0.3, b, size=12, bold=True, align="c", anchor="b",
             color="base" if k == 0 else "text")
        cum += v
    text(s, rx, zy + 0.05, zx + zw - rx, 0.3, "市場規模", size=12, bold=True, anchor="b")
    for i, r in enumerate(rows):
        cy = top + band * (i + 0.5)
        is_avg = i == len(rows) - 1
        text(s, lx, cy - 0.2, lw, 0.4, r[0], size=12, bold=True if is_avg else False, anchor="m")
        text(s, rx, cy - 0.2, zx + zw - rx, 0.4, f"100%＝{r[1]:,}億円", size=12, anchor="m",
             bold=is_avg, color="text")
    hline(s, zx, top + band * (len(rows) - 1), zw, color="note", wt=0.75, dash=True)
    _implication(s, [f"子育て世帯（市場最大の{segs[2][1]}億円）で当社は31%と首位を押さえている",
                     f"単身は12%、70代以上は15%と、全体平均（{avg_r[0]}%）を大きく下回る",
                     "単身は競合X、70代以上は競合Yが強く、同じ打ち手では取り返せない。層ごとに攻め方を分けるべきである"])


# ------------------------------------------------------------ 4-3 ウォーターフォール
def _p4_3(deck):
    s = _add(deck, "4-3", "chart_insight",
             chart_title="当社売上高の増減要因、2025→2026年度", unit="単位：億円")
    zx, zy, zw, zh = s.zone("content")
    steps = [("2025年度\n売上高", 2600, "total"), ("価格改定", 85), ("数量\n（既存品）", -60), ("新商品", 140),
             ("為替", 35), ("事業撤退", -90), ("2026年度\n売上高", None, "total")]
    legend(s, zx, zy, [("増加", "base"), ("減少", "neg"), ("合計", "other")], orient="h")
    frame = (zx, zy + 0.35, zw, zh - 0.35)
    inner = (zx + 0.05, zy + 0.5, zw - 0.1, zh - 1.05)
    vmin, vmax = 2300, 2860
    ch = waterfall(s, *frame, steps, size=12, gap=45, label_pad=40)
    _plot_at(ch, frame, inner)
    _scale(ch.value_axis, vmin, vmax)
    _transparent(ch)
    px, py, pw, ph = inner
    band = pw / len(steps)
    bw = band / 1.45
    yb = py + ph * (1 - (2350 - vmin) / (vmax - vmin))
    for j, st in enumerate(steps):
        if len(st) > 2:
            cx = px + band * (j + 0.5)
            box(s, cx - bw / 2 - 0.06, yb - 0.05, bw + 0.12, 0.09, "", fill="white", shape="parallelogram")
    _implication(s, ["新商品（＋140億円）と価格改定（＋85億円）で増収の大半を稼いだ",
                     "既存品の数量減（−60億円）は、値上げによる顧客離反が一因とみられる",
                     "為替の追い風（＋35億円）を除く実力ベースの増収は75億円で、既存品のてこ入れが次の課題である"])
    s.fill("footnote", "1. 縦軸は2,300億円から表示（合計の棒の白い斜線は省略記号）")


# ------------------------------------------------------------ 4-3-2 パレート／ABC分析
def _p4_3_2(deck):
    s = _add(deck, "4-3-2", "body",
             chart_title="品目別の売上高と累積構成比、2025年度", unit="単位：億円（棒）、%（折れ線）")
    zx, zy, zw, zh = s.zone("content")
    items = [("洗濯洗剤", 420), ("台所洗剤", 310), ("柔軟剤", 260), ("ボディ\nソープ", 190), ("シャン\nプー", 150),
             ("入浴剤", 110), ("ハンド\nソープ", 80), ("芳香剤", 60), ("住居用\n洗剤", 50), ("歯磨き粉", 40),
             ("消臭剤", 30), ("その他", 50)]
    tot = sum(v for _, v in items)
    cum, run = [], 0
    for _, v in items:
        run += v
        cum.append(run / tot * 100)
    nA, nB = 6, 3
    cw_ = 9.45
    frame = (zx, zy, cw_, zh)
    inner = (zx + 0.55, zy + 0.45, cw_ - 0.55, zh - 1.0)
    px, py, pw, ph = inner
    band = pw / len(items)
    # A帯の淡色（チャートの下に敷く）
    box(s, px, zy, band * nA, py + ph - zy, "", fill="bg_hi")
    text(s, px + 0.08, zy + 0.05, band * nA - 0.16, 0.3,
         f"Aランク：上位{nA}品目で売上の{cum[nA - 1]:.0f}%", size=12, bold=True, color="base")
    cats = [n for n, _ in items]
    ch = bar_chart(s, *frame, cats, {" ": [v for _, v in items]}, legend=False, gap=45, size=12, colors=["other"])
    pts = ch.plots[0].series[0].points
    for j in range(len(items)):
        pts[j].format.fill.solid()
        pts[j].format.fill.fore_color.rgb = rgb("base" if j < nA else "other")
    _scale(ch.value_axis, 0, tot)
    _flat_cats(ch)
    _plot_at(ch, frame, inner)
    _transparent(ch)
    lc = line_chart(s, *frame, cats, {"累積構成比": [round(c, 1) for c in cum]}, labels=None, legend=False,
                    value_axis=False, colors=["emph"], width=2.0, size=12)
    _scale(lc.value_axis, 0, 100)
    _between(lc)
    _hide_cat(lc.category_axis)
    _plot_at(lc, frame, inner)
    _transparent(lc)
    sr = lc.plots[0].series[0]
    for j in (nA - 1, nA + nB - 1):
        dl = sr.points[j].data_label
        dl.has_text_frame = True
        dl.text_frame.text = f"{cum[j]:.0f}%"
        dl.position = XL_LABEL_POSITION.ABOVE
        dl.font.size = Pt(12)
        dl.font.bold = True
        dl.font.color.rgb = rgb("emph")
    _rich_label_color(lc, "emph", bolds=[True])
    y80 = py + ph * 0.2
    line(s, px, y80, px + pw, y80, color="note", w=0.75, dash=True)
    text(s, zx, y80 - 0.13, 0.5, 0.26, "80%", size=12, color="note", anchor="m")
    text(s, zx, py - 0.13, 0.5, 0.26, "100%", size=12, color="note", anchor="m")
    # 右：ランク別の方針
    rx = zx + cw_ + 0.3
    rw = zx + zw - rx
    yy = col_header(s, rx, zy - 0.02, rw, "ランク別の方針")
    shareA = cum[nA - 1]
    shareB = cum[nA + nB - 1] - shareA
    shareC = 100 - cum[nA + nB - 1]
    blocks = [("A", f"{nA}品目・{shareA:.0f}%", "base", ["棚と販促費を集中", "欠品ゼロを最優先"]),
              ("B", f"{nB}品目・{shareB:.0f}%", "other", ["現状維持", "価格改定で採算改善"]),
              ("C", f"{len(items) - nA - nB}品目・{shareC:.0f}%", "other", ["統廃合を検討", "その他は中身を精査"])]
    bh = (zy + zh - yy - 0.1) / 3
    for k, (rk, sub, c, bl) in enumerate(blocks):
        by = yy + 0.1 + k * bh
        row_header(s, rx, by, rw, 0.36, f"{rk}ランク：{sub}", fill=c, size=12)
        text(s, rx + 0.02, by + 0.44, rw - 0.02, bh - 0.5, [(b, 1) for b in bl], size=12)


# ------------------------------------------------------------ 4-4 ラインチャート
def _p4_4(deck):
    s = _add(deck, "4-4", "chart_insight",
             chart_title="売上高営業利益率の推移、2016-25年度", unit="単位：%")
    zx, zy, zw, zh = s.zone("content")
    yrs = [str(y) for y in range(2016, 2026)]
    data = {"当社": [3.1, 3.4, 3.8, 4.5, 5.2, 5.9, 6.4, 7.0, 7.6, 8.3],
            "競合X": [7.8, 7.6, 7.9, 7.5, 7.2, 7.0, 6.9, 6.8, 6.6, 6.5],
            "競合Y": [5.5, 5.6, 5.3, 5.1, 5.4, 5.2, 5.0, 4.9, 5.0, 4.8],
            "競合Z": [4.2, 4.0, 3.6, 3.9, 3.5, 3.2, 3.4, 3.0, 2.9, 2.7]}
    ch = line_chart(s, zx, zy, zw, zh, yrs, data, labels=None, legend=False, highlight="当社", size=12,
                    number_format='0', width=2.25)
    _scale(ch.value_axis, 0, 10, 2)
    _between(ch)
    _plot_at(ch, (zx, zy, zw, zh), (zx + 0.4, zy + 0.1, zw - 1.65, zh - 0.5))
    for i, sr in enumerate(ch.plots[0].series):
        nm = list(data.keys())[i]
        c = "emph" if nm == "当社" else "note"
        if nm != "当社":
            sr.format.line.width = Pt(1.5)
            sr.marker.size = 5
        dl = sr.points[len(yrs) - 1].data_label
        dl.has_text_frame = True
        dl.text_frame.text = f"{nm} {data[nm][-1]:.1f}"
        dl.position = XL_LABEL_POSITION.RIGHT
        dl.font.size = Pt(12)
        dl.font.bold = nm == "当社"
        dl.font.color.rgb = rgb(c)
    names = list(data.keys())
    _rich_label_color(ch, ["emph" if n == "当社" else "note" for n in names], bolds=[n == "当社" for n in names])
    _implication(s, ["当社は9年で＋5.2pt改善し、2023年に競合Xを逆転した",
                     "改善の主因は、2019年からの不採算SKUの削減と、2021年からの販促費のROI管理である",
                     "競合X・Zは原材料高を価格に転嫁できず低下が続いており、差はさらに開く見込みである"])


# ------------------------------------------------------------ 4-5 散布図
def _p4_5_data():
    rnd = random.Random(21)
    pts = []
    for i in range(46):
        sales = round(min(48, max(0.8, rnd.lognormvariate(2.2, 0.85))), 1)
        cost = 31 - 5.0 * math.log(sales) + rnd.gauss(0, 3.0)
        pts.append((sales, round(min(37, max(6, cost)), 1)))
    return pts


def _p4_5(deck):
    pts = _p4_5_data()
    n = len(pts)
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    focus = [p for p in pts if p[0] < mx and p[1] > my]
    other = [p for p in pts if p not in focus]
    ts = sum(p[0] for p in pts)
    tc = sum(p[0] * p[1] for p in pts)
    fs = sum(p[0] for p in focus)
    fc = sum(p[0] * p[1] for p in focus)
    msg = MSG["4-5"].format(n=len(focus), share=round(fs / ts * 100), cshare=round(fc / tc * 100))
    s = _add(deck, "4-5", "chart_insight", message=msg,
             chart_title=f"取引先（小売チェーン）別の年間取引額と取引コスト比率、2025年度（N={n}）",
             unit="取引コスト＝物流費＋販促費＋リベート")
    zx, zy, zw, zh = s.zone("content")
    xmax, ymax = 50, 40
    frame = (zx, zy, zw, zh)
    inner = (zx + 0.55, zy + 0.3, zw - 0.7, zh - 0.9)
    px, py, pw, ph = inner
    X = lambda v: px + pw * v / xmax
    Y = lambda v: py + ph * (1 - v / ymax)
    # 注目ゾーン（チャートの下に敷く）
    box(s, px, py, X(mx) - px, Y(my) - py, "", fill="bg_hi")
    # 長い系列を先に置く（短い系列が先だと LibreOffice で消えるため）。注目は後ろ＝前面に描かれる
    ser = {"その他": other, "注目": focus} if len(other) >= len(focus) else {"注目": focus, "その他": other}
    ch = scatter_chart(s, *frame, ser, colors=["emph" if k == "注目" else "other" for k in ser], size=12,
                       marker_size=8, legend=False, y_fmt='0"%"')
    _scale(ch.category_axis, 0, xmax, 10)
    _scale(ch.value_axis, 0, ymax, 10)
    _plot_at(ch, frame, inner)
    _transparent(ch)
    line(s, X(mx), py, X(mx), py + ph, color="note", w=1.0, dash=True)
    line(s, px, Y(my), px + pw, Y(my), color="note", w=1.0, dash=True)
    text(s, X(mx) + 0.06, py + 0.02, 2.2, 0.26, f"平均 {mx:.1f}億円", size=12, color="note")
    text(s, px + pw - 1.3, Y(my) - 0.3, 1.3, 0.26, f"平均 {my:.1f}%", size=12, color="note", align="r")
    text(s, px + 0.08, py + 0.04, X(mx) - px - 0.12, 0.5,
         [("小口・高コスト", 0, {"bold": True, "color": "emph"}), (f"{len(focus)}社", 0, {"color": "emph"})],
         size=12)
    text(s, px + pw - 2.0, py + ph - 0.62, 1.95, 0.26, "大口・低コスト", size=12, color="note", align="r")
    text(s, zx, zy - 0.02, 2.4, 0.26, "取引コスト比率（%）", size=12, color="note")
    text(s, px + pw - 2.4, zy + zh - 0.28, 2.4, 0.26, "年間取引額（億円）", size=12, color="note", align="r")
    _implication(s, [f"平均以下の取引額で平均以上のコストがかかる取引先が{len(focus)}社（全{n}社の{len(focus) / n * 100:.0f}%）",
                     f"この{len(focus)}社の取引コスト比率は加重平均{fc / fs:.1f}%と、全体（{tc / ts:.1f}%）より高い",
                     "配送頻度の見直しと、販促の上限設定で取引条件を再交渉すべきである"])
    s.fill("footnote", "1. 平均は取引先の単純平均。点1つが取引先1社")


# ------------------------------------------------------------ 4-5-2 散布図2：時系列
def _p4_5_2(deck):
    s = _add(deck, "4-5-2", "chart_insight",
             chart_title="事業別の市場成長率と営業利益率、2020→2025年度", unit="円の面積＝売上高")
    zx, zy, zw, zh = s.zone("content")
    biz = [("衣料用洗剤", (1.5, 9.5, 800), (0.8, 7.0, 780), False, "r"),
           ("台所用品", (2.5, 5.0, 400), (1.8, 3.0, 380), False, "r"),
           ("ヘアケア", (3.5, 2.5, 300), (4.2, 4.8, 350), False, "r"),
           ("スキンケア", (5.5, 3.5, 150), (7.0, 10.5, 320), True, "r"),
           ("ペットケア", (8.5, -1.0, 60), (10.0, 8.0, 220), True, "t"),
           ("海外", (11.0, 1.0, 250), (8.0, 2.5, 420), False, "b")]
    x0, x1, y0, y1 = 0, 12, -2, 14
    px, py = zx + 0.55, zy + 0.4
    pw, ph = zw - 0.65, zh - 0.95
    X = lambda v: px + pw * (v - x0) / (x1 - x0)
    Y = lambda v: py + ph * (1 - (v - y0) / (y1 - y0))
    D = lambda sales: 0.8 * math.sqrt(sales / 800)
    # 軸・目盛り
    legend(s, zx + zw - 3.6, zy - 0.02, [("2020年度", "equal"), ("2025年度", "base")], orient="h", shape="oval")
    text(s, zx, zy - 0.02, 2.2, 0.26, "営業利益率（%）", size=12, color="note")
    for v in range(y0, y1 + 1, 4):
        text(s, zx, Y(v) - 0.13, 0.45, 0.26, f"{v}", size=12, color="note", align="r", anchor="m")
    for v in range(x0, x1 + 1, 2):
        text(s, X(v) - 0.3, py + ph + 0.04, 0.6, 0.24, f"{v}", size=12, color="note", align="c")
    text(s, px + pw - 3.2, py + ph + 0.3, 3.2, 0.24, "市場成長率（%、直近5年の年平均）", size=12, color="note", align="r")
    line(s, px, py + ph, px + pw, py + ph, color="other", w=0.75)
    line(s, px, py, px, py + ph, color="other", w=0.75)
    line(s, px, Y(0), px + pw, Y(0), color="rule", w=0.75)
    tot = sum(b[2][2] for b in biz)
    avg = sum(b[2][1] * b[2][2] for b in biz) / tot
    line(s, px, Y(avg), px + pw, Y(avg), color="note", w=0.75, dash=True)
    text(s, px + pw - 2.6, Y(avg) + 0.04, 2.6, 0.26, f"2025年度の全社平均 {avg:.1f}%", size=12, color="note",
         align="r")
    for nm, a, b, hl, pos in biz:
        bubble(s, X(a[0]), Y(a[1]), D(a[2]), fill="equal")
    for nm, a, b, hl, pos in biz:
        c = "emph" if hl else "base"
        bubble(s, X(b[0]), Y(b[1]), D(b[2]), fill=c)
        # 矢印（縁から縁へ）
        ax_, ay, bx_, by_ = X(a[0]), Y(a[1]), X(b[0]), Y(b[1])
        dist = math.hypot(bx_ - ax_, by_ - ay)
        ux, uy = (bx_ - ax_) / dist, (by_ - ay) / dist
        ra, rb = D(a[2]) / 2 + 0.02, D(b[2]) / 2 + 0.03
        if dist > ra + rb + 0.08:
            line(s, ax_ + ux * ra, ay + uy * ra, bx_ - ux * rb, by_ - uy * rb, color="note", w=1.0, arrow="end")
        r = D(b[2]) / 2
        if pos == "r":
            text(s, bx_ + r + 0.06, by_ - 0.14, 1.3, 0.28, nm, size=12, bold=True, color=c, anchor="m")
        elif pos == "t":
            text(s, bx_ - 0.65, by_ - r - 0.3, 1.3, 0.28, nm, size=12, bold=True, color=c, align="c", anchor="b")
        else:
            text(s, bx_ - 0.65, by_ + r + 0.02, 1.3, 0.28, nm, size=12, bold=True, color=c, align="c", anchor="t")
    _implication(s, ["スキンケアは売上が2倍強になり、利益率も3.5%→10.5%に改善した",
                     "ペットケアは赤字から8.0%へ転じ、市場成長率も10%と最も高い",
                     "衣料用洗剤は依然として最大の柱だが、成長も利益率も鈍化しており、2事業への投資配分を増やすべきである"])
    s.fill("footnote", "1. 市場成長率は2020年度が2015-20年、2025年度が2020-25年の年平均。全社平均は売上高加重")


# ------------------------------------------------------------ 4-6 インパクトと実現可能性
def _p4_6(deck):
    s = _add(deck, "4-6", "message_only")
    mx_, my_, mw, mh = ML + 0.35, 1.65, 7.4, 4.6
    ax, ay, aw, ah = matrix2x2(s, mx_, my_, mw, mh, "実現可能性（投資額・難易度・期間）", "", highlight=1,
                               quads=["条件を整えて着手", "優先して着手", "見送り", "すぐやる（小粒）"], size=12)
    _vlabel(s, ML - 0.02, ay + ah / 2 - 0.7, 0.4, 1.4, "インパクト", size=12)
    ms = [("主力3ブランドの価格改定", 0.80, 0.86), ("販促費のROI管理の導入", 0.88, 0.66),
          ("下位20%のSKU削減", 0.66, 0.62), ("EC定期便の拡大", 0.58, 0.80),
          ("新ブランドの立ち上げ", 0.30, 0.84), ("物流拠点の統廃合", 0.40, 0.62),
          ("東南アジアの販路拡大", 0.16, 0.70), ("量販店向け棚割提案の標準化", 0.74, 0.36),
          ("営業日報のデジタル化", 0.90, 0.18), ("サンプリング施策の見直し", 0.62, 0.22),
          ("CRMデータ基盤の構築", 0.24, 0.34), ("共同配送の検討", 0.38, 0.16)]
    for k, (nm, f, im) in enumerate(ms):
        pr = f > 0.5 and im > 0.5
        num_circle(s, ax + f * aw, ay + (1 - im) * ah, k + 1, d=0.34, fill="base" if pr else "other", size=12)
    rx = mx_ + mw + 0.4
    rw = MR - rx
    yy = col_header(s, rx, 1.6, rw, "施策一覧（番号＝優先順）")
    rh = (6.25 - yy - 0.05) / len(ms)
    for k, (nm, f, im) in enumerate(ms):
        pr = f > 0.5 and im > 0.5
        cy = yy + 0.05 + rh * (k + 0.5)
        num_circle(s, rx + 0.17, cy, k + 1, d=0.3, fill="base" if pr else "other", size=12)
        text(s, rx + 0.45, cy - 0.15, rw - 0.45, 0.3, nm, size=12, anchor="m", bold=pr,
             color="base" if pr else "text")
    hline(s, rx, yy + 0.05 + rh * 4, rw, color="rule", wt=0.5)
    s.fill("footnote", "1. インパクト＝3年後の営業利益への効果、実現可能性＝投資額・難易度・期間の総合評価（経営企画部の評価）")


# ------------------------------------------------------------ 4-7 POI
def _p4_7(deck):
    s = _add(deck, "4-7", "chart_insight",
             chart_title="成長施策のポートフォリオ（10施策）", unit="円の面積＝投資額（億円）")
    zx, zy, zw, zh = s.zone("content")
    rows = ["既存領域\n（当社が熟知）", "隣接領域\n（他社は知るが\n当社は未経験）", "新領域\n（事業自体が\n不確実）"]
    colsn = ["1年以内", "1〜3年", "3年超"]
    gx, gw = zx + 1.55, zw - 1.55
    gy, gh = zy + 0.4, zh - 0.75
    cw_, rh = gw / 3, gh / 3
    legend_y = zy - 0.02
    bubble(s, gx + 0.1, legend_y + 0.13, 0.2, fill="equal")
    text(s, gx + 0.28, legend_y, 2.2, 0.26, "効果を見積もり済み", size=12, anchor="m")
    b = box(s, gx + 2.4, legend_y + 0.03, 0.2, 0.2, "", fill=None, shape="oval", line="note", dash=True)
    text(s, gx + 2.68, legend_y, 2.3, 0.26, "効果が未見積もり", size=12, anchor="m")
    text(s, zx, legend_y, 1.5, 0.26, "事業領域", size=12, bold=True, color="base")
    box(s, gx, gy, gw, gh, "", fill=None, line="other")
    for k in (1, 2):
        vline(s, gx + cw_ * k, gy, gh, color="rule", dash=True)
        hline(s, gx, gy + rh * k, gw, color="rule", dash=True)
    for r, nm in enumerate(rows):
        text(s, zx, gy + rh * r, 1.45, rh, nm, size=12, anchor="m")
    for c, nm in enumerate(colsn):
        text(s, gx + cw_ * c, gy + gh + 0.04, cw_, 0.26, nm, size=12, align="c", bold=True)
    D = lambda inv: 0.72 * math.sqrt(inv / 40)
    # (名前, 列, 行, セル内x, セル内y, 投資額, 効果を見積もり済みか)
    ini = [("販促費の最適化", 0, 0, 0.14, 0.27, 5, True), ("SKUの削減", 0, 0, 0.14, 0.73, 3, True),
           ("物流拠点の統合", 1, 0, 0.18, 0.5, 25, True), ("生産の自動化", 2, 0, 0.2, 0.5, 40, True),
           ("業務用ルート開拓", 0, 1, 0.14, 0.5, 8, False), ("EC定期便の拡大", 1, 1, 0.16, 0.5, 15, True),
           ("東南アジア販路", 2, 1, 0.19, 0.5, 30, False),
           ("詰替え回収", 1, 2, 0.14, 0.27, 12, False), ("ペット新事業", 1, 2, 0.14, 0.73, 20, False),
           ("新素材研究", 2, 2, 0.2, 0.5, 35, False)]
    for nm, c, r, fx, fy, inv, clear in ini:
        cx = gx + cw_ * (c + fx)
        cy = gy + rh * (r + fy)
        d = D(inv)
        if clear:
            bubble(s, cx, cy, d, fill="equal")
        else:
            box(s, cx - d / 2, cy - d / 2, d, d, "", fill=None, shape="oval", line="note", dash=True, line_w=1.0)
        lx = cx + max(d / 2, 0.12) + 0.06
        text(s, lx, cy - 0.21, gx + cw_ * (c + 1) - lx - 0.04, 0.42,
             [(nm, 0), (f"{inv}億円", 0, {"color": "note"})], size=12, anchor="m")
    _implication(s, ["10施策中7件が3年以内に効果の出る案件で、足元の改善に偏っている",
                     "新領域の3施策（計67億円）は、いずれも効果の見積もりが終わっていない",
                     "新領域は小さく試す案件を増やし、FSとROIの検討を前倒しすべきである"])
    s.fill("footnote", "1. 横軸＝効果が出始める時期、縦軸＝事業領域についての当社の知見。数字は投資額（億円）")


# ------------------------------------------------------------ 4-9 マリメッコ
def _p4_9(deck):
    s = _add(deck, "4-9", "body",
             chart_title="ホームケア4市場の競合シェア、2025年度", unit="横幅＝市場規模（億円）、縦＝シェア（%）")
    zx, zy, zw, zh = s.zone("content")
    segs = [("衣料用洗剤", 1800, [30, 35, 15, 20]), ("台所用洗剤", 900, [20, 25, 40, 15]),
            ("柔軟剤", 700, [45, 20, 20, 15]), ("住居用洗剤", 500, [10, 30, 25, 35])]
    names = ["当社", "競合X", "競合Y", "その他"]
    cols = ["base", "emph2", "equal", "bg_soft"]
    mx_, mw = zx + 1.1, 9.2
    marimekko(s, mx_, zy, mw, zh, segs, names, colors=cols, size=12)
    tot = sum(sg[1] for sg in segs)
    total = [sum(sg[1] * sg[2][k] for sg in segs) / tot for k in range(4)]
    h_in = zh - 0.3 - 0.3
    y_bot = zy + zh - 0.3
    # 左：会社名（最初の市場の区画に合わせる）
    cum = 0
    for k, nm in enumerate(names):
        sh = segs[0][2][k]
        cy = y_bot - h_in * (cum + sh / 2) / 100
        text(s, zx, cy - 0.15, 1.0, 0.3, nm, size=12, bold=k == 0, anchor="m", color="base" if k == 0 else "text")
        cum += sh
    # 右：全市場計のシェア
    rx = mx_ + mw + 0.35
    rw = MR - rx
    text(s, rx, zy, rw, 0.25, f"4市場計（{tot:,}）", size=12, bold=True, align="c", anchor="b")
    cum = 0
    for k, nm in enumerate(names):
        cy = y_bot - h_in * (cum + total[k] / 2) / 100
        hl = k == 0
        _pill(s, rx + rw / 2, cy, f"{nm} {total[k]:.0f}%", fill="emph" if hl else "bg_soft",
              color="white" if hl else "base", w=min(rw, 1.6), h=0.32, bold=hl)
        cum += total[k]
    vline(s, rx - 0.17, zy + 0.3, h_in, color="rule", dash=True)
    s.fill("footnote", "1. 4市場計のシェアは市場規模で加重。シェアは金額ベース")


# ------------------------------------------------------------ 4-8 競合ポジショニングマップ
def _p4_8(deck):
    s = _add(deck, "4-8", "chart_insight",
             chart_title="主要7社のポジショニング（価格帯×品揃えの専門性）、2025年度", unit="円の面積＝国内売上高（億円）")
    zx, zy, zw, zh = s.zone("content")
    px, py = zx + 0.45, zy + 0.1
    pw, ph = zw - 0.5, zh - 0.5
    X = lambda v: px + pw * v
    Y = lambda v: py + ph * (1 - v)
    D = lambda sales: 1.15 * math.sqrt(sales / 1800)
    # ホワイトスペース（背景）
    wx0, wx1, wy0, wy1 = 0.63, 0.98, 0.64, 0.97
    box(s, X(wx0), Y(wy1), X(wx1) - X(wx0), Y(wy0) - Y(wy1),
        [("ホワイトスペース", 0, {"bold": True}), ("高価格×専門特化", 0)], fill="bg_soft", color="emph", size=12,
        line="emph", line_w=1.25, dash=True, anchor="t", align="l", inset=0.12)
    line(s, px, py + ph, px + pw, py + ph, color="text", w=1.0, arrow="end")
    line(s, px, py + ph, px, py, color="text", w=1.0, arrow="end")
    line(s, X(0.5), py, X(0.5), py + ph, color="rule", dash=True)
    line(s, px, Y(0.5), px + pw, Y(0.5), color="rule", dash=True)
    text(s, px, py + ph + 0.05, pw, 0.26, "価格帯（平均単価指数）", size=12, color="note", align="c")
    text(s, px, py + ph + 0.05, 0.8, 0.26, "低価格", size=12, color="note")
    text(s, px + pw - 0.8, py + ph + 0.05, 0.8, 0.26, "高価格", size=12, color="note", align="r")
    _vlabel(s, zx, py + ph / 2 - 0.85, 0.3, 1.7, "品揃えの専門性", size=12)
    text(s, zx, py + ph - 0.5, 0.35, 0.5, "汎\n用", size=12, color="note", align="c", anchor="b")
    text(s, zx, py, 0.35, 0.5, "専\n門", size=12, color="note", align="c")
    cos = [("競合X", 0.52, 0.26, 1800, "r"), ("当社", 0.60, 0.42, 1200, "r"), ("競合Y", 0.20, 0.22, 1100, "r"),
           ("競合Z", 0.72, 0.52, 600, "r"), ("A社", 0.30, 0.64, 350, "r"), ("B社", 0.86, 0.33, 250, "r"),
           ("C社", 0.14, 0.82, 150, "r")]
    for nm, x, y, sales, side in cos:
        us = nm == "当社"
        d = D(sales)
        bubble(s, X(x), Y(y), d, fill="base" if us else "other")
        text(s, X(x) + d / 2 + 0.05, Y(y) - 0.14, 1.5, 0.28, f"{nm}（{sales:,}）", size=12, anchor="m",
             bold=us, color="base" if us else "text")
    _implication(s, ["売上上位3社（競合X・当社・競合Y）は中価格以下×汎用に集中し、値下げ競争に陥っている",
                     "高価格×専門特化（敏感肌・プロ用途）は、主要7社のいずれも手薄な空白地帯である",
                     "当社の皮膚科学の知見を生かせる領域であり、専門ブランドでの先行参入を検討すべきである"])
    s.fill("footnote", "1. 価格帯＝主要品目の平均店頭単価を業界平均＝0.5として指数化。専門性＝特定用途向けSKUの比率")
