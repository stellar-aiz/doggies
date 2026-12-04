"""p2_compare — カテゴリ2「1次元の比較（定性）」＋カテゴリ3「2次元の比較（定性）〜チャートの基本形〜」前半
ケースは全スライド共通：中堅の日用品メーカー「当社」（ヘアケア・スキンケア・ホームケアの3事業、売上410億円）が、
国内の収益改善（価格改定・小売との関係強化）と、スキンケアの成長投資（D2C・東南アジア）を検討している。"""
import sys; sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..'))
from slide_kit import *

CAT2 = "1次元の比較（定性）"
CAT3 = "2次元の比較（定性）"
SRC = "出所：架空のデータ（型の説明用）"
L5, L9 = "body", "message_only"

PATTERNS = [
    {"id": "2-1", "name": "比較（観点の行見出し＋丸矢印）", "category": CAT2,
     "layout": L9, },
    {"id": "2-2", "name": "比較天秤", "category": CAT2,
     "layout": L9, },
    {"id": "2-3", "name": "Good/Bad・Dos & Don'ts・陥りがちな罠と成功の鍵", "category": CAT2,
     "layout": L9, },
    {"id": "3-1", "name": "チャートの基本形", "category": CAT3,
     "layout": L9, },
    {"id": "3-2", "name": "基本形：定量表現", "category": CAT3,
     "layout": L9, },
    {"id": "3-3", "name": "基本形：ウォーターフォール", "category": CAT3,
     "layout": L9, },
    {"id": "3-4", "name": "ヒートマップ", "category": CAT3,
     "layout": L5 + "（chart_title・unit を使用）", },
    {"id": "3-5", "name": "成績表（評価レンジ）", "category": CAT3,
     "layout": L9, },
    {"id": "3-6", "name": "進捗度合い（信号機）", "category": CAT3,
     "layout": L9, },
    {"id": "3-7", "name": "進捗度合い（ムーン）", "category": CAT3,
     "layout": L9, },
]

MSG = {
    "2-1": "競合Xは店頭販促で棚を押さえ、当社は商品力頼み。棚シェア8ptの差は販促投資の差が主因である",
    "2-2": "値上げによる利益改善の18億円が数量減のリスク6億円を上回るため、10月に5%の価格改定を実施すべき",
    "2-3": "D2C失敗の多くは“売上目標先行”に起因する。継続率を主KPIに置き、専任チームで小さく始めるべき",
    "3-1": "3事業のうち市場の成長と当社の強みが重なるのはスキンケア。経営資源を優先的に配分すべき",
    "3-2": "成分重視層はEC購入が52%、リピート率も71%と最も高い。D2Cの中核ターゲットに据えるべき",
    "3-3": "2030年の売上+100億円のうち最大の35億円は東南アジア。ただし確度が低く、早期の現地検証が必要",
    "3-4": "市場増分はインドネシア・ベトナムのスキンケアとメンズに集中する。進出はこの2国×2カテゴリに絞るべき",
    "3-5": "取引先の評価は品質・物流で高い一方、売場・販促の提案は平均2.1と最低。提案体制の強化が急務である",
    "3-6": "価格改定の商談は5社中2社が合意圏内だが、E社は価格と販促の両方で難航しており役員同行で立て直す",
    "3-7": "価格改定に向けた社内施策は8項目中3項目が完了し、残る販促費の再配分と数量減の試算が10月の山場になる",
}



def _notes(pid, extra=None):
    """ノートは 05b_pattern_details.md から作る（解説の正本は05b。ここに文章を書かない）"""
    return pattern_notes(pid, MSG[pid])


def _add(deck, pid, layout=L9, source=SRC, **kw):
    p = next(q for q in PATTERNS if q["id"] == pid)
    return deck.add(layout, tracker=f"型 {pid}｜{p['category']}｜{p['name']}", message=MSG[pid], source=source,
                    notes=_notes(pid), **kw)


# ------------------------------------------------------------ helpers (module-local)
def _tw(t, size):
    """文字列のおおよその幅（インチ）"""
    return sum(1.0 if ord(c) > 0x2E80 else 0.62 for c in t) * size / 72


def _para_sizes(shp, sizes):
    """図形内の段落ごとに文字サイズを変える（sizes[i] = i段落目のpt）"""
    for p, sz in zip(shp.text_frame.paragraphs, sizes):
        for r in p.runs:
            r.font.size = Pt(sz)
    return shp


def _hlegend(s, x, y, items, size=12, sw=0.16, gap=0.28, shape="rect", right=None):
    """横並びの凡例（項目幅を文字数から計算）。right を渡すと右端をそろえる"""
    widths = [sw + 0.07 + _tw(lb, size) + 0.12 for lb, _ in items]
    total = sum(widths) + gap * (len(items) - 1)
    xx = right - total if right is not None else x
    for (lb, col), wd in zip(items, widths):
        box(s, xx, y + 0.04, sw, sw, "", fill=col, shape=shape, line="other" if col in ("white", "bg_soft") else None)
        text(s, xx + sw + 0.07, y - 0.02, wd - sw - 0.07, 0.28, lb, size=size, anchor="m")
        xx += wd + gap
    return total


def _head(s, x, y, w, title, align="l", size=14, rule=True):
    """中央寄せもできる列見出し（太字＋下線）"""
    text(s, x, y, w, 0.3, title, size=size, bold=True, color="base", anchor="b", align=align)
    if rule:
        hline(s, x, y + 0.34, w, color="base", wt=1.0)
    return y + 0.4


def _pill(s, cx, cy, w, h, t, fill="bg_hi", color="base", size=12, line_c=None, bold=False):
    b = box(s, cx - w / 2, cy - h / 2, w, h, t, fill=fill, color=color, size=size, shape="round", inset=0.02,
            line=line_c, bold=bold)
    try:
        b.adjustments[0] = 0.5
    except Exception:
        pass
    return b


def _pad(shp, top=0.12, lr=None):
    tf = shp.text_frame
    tf.margin_top = Inches(top)
    if lr is not None:
        tf.margin_left = tf.margin_right = Inches(lr)
    return shp


# ============================================================ build
def build(deck):
    _p2_1(deck)
    _p2_2(deck)
    _p2_3(deck)
    _p3_1(deck)
    _p3_2(deck)
    _p3_3(deck)
    _p3_4(deck)
    _p3_5(deck)
    _p3_6(deck)
    _p3_7(deck)


# ------------------------------------------------------------ 2-1 比較（見出し＋丸矢印）
def _p2_1(deck):
    s = _add(deck, "2-1")
    y0, y1 = 1.7, 6.3
    rw, gap = 2.0, 0.7
    x0 = ML + rw + 0.25
    cw = (MR - x0 - gap) / 2
    xs = [x0, x0 + cw + gap]
    heads = ["当社：商品力で指名買いを狙う", "競合X：店頭販促で棚を押さえる"]
    rows = [
        ("販促投資", ("売上高比3%（業界平均5%）", "テレビCM中心で、店頭への投下は限定的"),
                     ("売上高比7%", "店頭POP・試供品・アプリクーポンに集中投下")),
        ("棚の取り方", ("定番棚の維持が中心", "エンド・特設棚の獲得は年4回にとどまる"),
                       ("本部商談で棚割を先取り", "エンド・特設棚を年12回獲得")),
        ("新商品", ("年2品を投入し、時間をかけて育成", "成分・機能の訴求で指名買いを狙う"),
                   ("年6品を投入し、売れ筋だけを残す", "季節限定品で話題と来店のきっかけを作る")),
        ("主な顧客層", ("30〜40代の指名買い層", "20代の認知率は28%と低い"),
                       ("20〜30代のお試し層", "20代の認知率は61%")),
        ("結果", ("ドラッグストアの棚シェア12%", "リピート率は高いが、新規顧客の獲得が弱い"),
                 ("ドラッグストアの棚シェア20%", "新規顧客の比率は高いが、指名買いは少ない")),
    ]
    focus = 0    # 結論（販促投資の差）に効く行
    for x, hd in zip(xs, heads):
        top = col_header(s, x, y0, cw, hd)
    _para_sizes(circle_arrow(s, x0 + cw + gap / 2, y0 + 0.17, d=0.42, kind="vs"), [16])
    top += 0.08
    rh = (y1 - top) / len(rows)
    for r, (lb, a, b) in enumerate(rows):
        ry = top + r * rh
        if r == focus:
            box(s, x0 - 0.1, ry + 0.04, MR - x0 + 0.1, rh - 0.08, "", fill="bg_hi")
        row_header(s, ML, ry + 0.08, rw, rh - 0.16, lb, fill="base")
        for x, (main, sub) in zip(xs, (a, b)):
            text(s, x, ry + 0.04, cw, rh - 0.08, [(main, 1, {"bold": r == focus}), (sub, 2)], size=14, space=2, anchor="m")
        if r < len(rows) - 1:
            hline(s, x0, ry + rh, MR - x0, color="rule", wt=0.5)


# ------------------------------------------------------------ 2-2 比較天秤
def _p2_2(deck):
    s = _add(deck, "2-2")
    box(s, ML, 1.65, CW, 0.42, "論点：10月に主力ヘアケア製品の価格を平均5%引き上げるべきか", fill="bg_soft", color="base",
        size=14, bold=True, align="l", inset=0.15)
    px, py = SW / 2, 5.62                     # 支点
    dx, dy = 3.32, 0.4                        # 棒の傾き
    lcx, rcx = px - dx, px + dx               # 皿の中心 x
    bw, bh = 4.6, 2.3
    ly_end, ry_end = py + dy, py - dy         # 棒の端
    l_plate, r_plate = ly_end - 0.28, ry_end - 0.28
    # 箱（重い＝左が下）
    lb_y, rb_y = l_plate - 0.1 - bh, r_plate - 0.1 - bh
    items = [
        (lcx, lb_y, "base", "値上げの効果：営業利益 +18億円/年",
         [("原材料・物流費の上昇を吸収できる", 1), ("上昇分は年14億円（2025年度比）", 2),
          ("単価+5%で粗利率が2.5pt回復する", 1),
          ("競合との価格差は開かない", 1), ("競合2社は春に値上げ済み", 2)]),
        (rcx, rb_y, "other", "値上げのリスク：営業利益 −6億円/年",
         [("販売数量が3〜4%減少する", 1), ("過去2回の値上げ実績から推計", 2),
          ("一部の顧客が小売のPBへ流出する", 1),
          ("特売条件の見直しを求められる", 1), ("大手2チェーンが要求する見込み", 2)]),
    ]
    for cx, by, col, hd, bd in items:
        box(s, cx - bw / 2, by, bw, 0.46, hd, fill=col, size=14, bold=True, align="l", inset=0.15)
        b = box(s, cx - bw / 2, by + 0.46, bw, bh - 0.46, bd, fill="white", line=col, line_w=1.0, color="text",
                size=14, align="l", anchor="t", inset=0.15, space=6)
        _pad(b, 0.12)
    # 皿・吊り線・棒・支点
    for cx, pl, ye in ((lcx, l_plate, ly_end), (rcx, r_plate, ry_end)):
        line(s, cx - 2.1, pl, cx + 2.1, pl, color="base", w=2.25)
        line(s, cx, pl, cx, ye, color="base", w=1.5)
    line(s, lcx, ly_end, rcx, ry_end, color="base", w=2.5)
    box(s, px - 0.3, py, 0.6, 0.55, "", fill="base", shape="triangle")
    line(s, px - 0.75, py + 0.56, px + 0.75, py + 0.56, color="base", w=2.25)
    # 重さの矢印
    ax_l, ax_r = 0.72, 12.6
    line(s, ax_l, lb_y + 0.1, ax_l, lb_y + bh - 0.35, color="base", w=1.5, arrow="end")
    text(s, ML, lb_y + bh - 0.3, 0.45, 0.28, "重い", size=12, bold=True, color="base", align="c")
    line(s, ax_r, rb_y + bh - 0.1, ax_r, rb_y + 0.35, color="other", w=1.5, arrow="end")
    text(s, ax_r - 0.225, rb_y + 0.02, 0.45, 0.28, "軽い", size=12, bold=True, color="note", align="c")


# ------------------------------------------------------------ 2-3 陥りがちな罠と成功の鍵
def _p2_3(deck):
    s = _add(deck, "2-3")
    y0, y1, gap = 1.65, 6.3, 0.73
    cw = (CW - gap) / 2
    pairs = [
        (("売上目標の先行", "初年度から売上目標を置き、広告費をかけて無理に顧客を獲得する"),
         ("顧客起点のKPI", "初年度の主KPIは継続率と顧客生涯価値。売上目標は2年目から")),
        (("全方位の品ぞろえ", "既存の全商品をECに並べ、ブランドの尖りがなくなる"),
         ("ヒーロー商品への絞り込み", "3品に絞り、開発ストーリーで指名買いを作る")),
        (("既存組織での兼務", "営業・マーケティングの兼務で、意思決定が月単位で遅れる"),
         ("独立した専任チーム", "10名の専任チームに予算と決裁権を渡し、週次で判断する")),
        (("取引先との対立", "ECで値引きし、既存の小売と価格で競合して関係が悪化する"),
         ("チャネル間の役割分担", "EC限定品と価格ルールを事前に取引先と合意しておく")),
        (("運営の外部任せ", "サイト運営を代理店に任せきりにし、顧客データが社内に残らない"),
         ("データの内製化", "顧客データと分析は自社で持ち、改善を週次で回す")),
    ]
    cols = [(ML, "bg_soft", False, "陥りがちな罠"), (ML + cw + gap, "bg_hi", True, "成功の鍵")]
    pad = 0.2
    hy = y0 + 0.12
    for x, bg, ok, title in cols:
        box(s, x, y0, cw, y1 - y0, "", fill=bg)
        check(s, x + pad + 0.16, hy + 0.2, ok=ok, d=0.32)
        text(s, x + pad + 0.45, hy, cw - 2 * pad - 0.45, 0.4, title, size=14, bold=True, color="base", anchor="m")
        hline(s, x + pad, hy + 0.5, cw - 2 * pad, color="base", wt=1.0)
    top = hy + 0.6
    rh = (y1 - 0.08 - top) / len(pairs)
    for r, pr in enumerate(pairs):
        ry = top + r * rh
        for (x, _, ok, _), (hd, ds) in zip(cols, pr):
            text(s, x + pad, ry + 0.08, cw - 2 * pad, rh - 0.12,
                 [(f"**{hd}**", 0, {"color": "base"}), (ds, 0)], size=12)
            if r < len(pairs) - 1:
                hline(s, x + pad, ry + rh, cw - 2 * pad, color="rule", wt=0.5)
        circle_arrow(s, ML + cw + gap / 2, ry + rh / 2, d=0.3, kind="next")


# ------------------------------------------------------------ 3-1 チャートの基本形
def _p3_1(deck):
    s = _add(deck, "3-1")
    x, y, w, h, row_w, gap = ML, 1.65, CW, 4.65, 2.2, 0.25
    # 強調行（スキンケア）の背景：basic_form と同じ計算で位置を出して先に敷く
    top = y + 0.3 + 0.24 + 0.1 + 0.08
    rh = (y + h - top) / 3
    box(s, x + row_w + 0.08, top + rh + 0.04, w - row_w - 0.08, rh - 0.08, "", fill="bg_hi")
    cols = ["市場環境", "当社の立ち位置", "今後の打ち手"]
    units = ["国内市場の成長率（2025-30年、年率）", "国内シェア・順位（2025年）", "優先度と主な施策"]
    rows = [["ヘアケア", "売上180億円"], ["スキンケア", "売上120億円"], ["ホームケア", "売上110億円"]]
    cells = [
        [[("市場は年0.5%で横ばい", 1), ("高価格帯のみ年3%で成長", 2)],
         [("シェア14%で3位", 1), ("高価格帯のシェアは5%と低い", 2)],
         [("**優先度：中**", 1), ("高価格帯の新ラインを投入", 2), ("既存品は価格改定で収益を確保", 2)]],
        [[("市場は年2.5%で成長", 1), ("男性・敏感肌向けは年8%", 2)],
         [("シェア6%で7位", 1), ("敏感肌向けは指名買い率が高い", 2)],
         [("**優先度：高**", 1), ("敏感肌ブランドを重点的に拡大", 2), ("D2Cと東南アジア展開を先行", 2)]],
        [[("市場は年0.5%で縮小", 1), ("詰め替え・大容量へシフト", 2)],
         [("シェア9%で4位", 1), ("PBとの価格競争で利益率低下", 2)],
         [("**優先度：低**", 1), ("SKUを3割削減し収益改善", 2), ("PB製造の受託も選択肢", 2)]],
    ]
    basic_form(s, x, y, w, h, cols, rows, cells, row_w=row_w, units=units, gap=gap, size=14)


# ------------------------------------------------------------ 3-2 基本形：定量表現
def _p3_2(deck):
    s = _add(deck, "3-2", source="出所：当社顧客調査（n=3,000）をもとにした架空のデータ（型の説明用）",
             footnote="1. 過去1年間に同じブランドを2回以上購入した顧客の割合")
    segs = [
        ("A. ブランド志向層", 12, 3200, 62, [30, 10, 35, 25]),
        ("B. 成分重視・情報収集層", 18, 2600, 71, [35, 5, 52, 8]),
        ("C. トレンド追随層", 25, 1800, 38, [45, 15, 30, 10]),
        ("D. 価格重視・まとめ買い層", 27, 1100, 45, [55, 30, 10, 5]),
        ("E. 無関心・ついで買い層", 18, 800, 22, [40, 50, 5, 5]),
    ]
    avg = ("全体平均", "100%", "1,740", "46%", [43, 23, 25, 9])
    focus = 1
    ch_names = ["ドラッグストア", "スーパー", "EC", "その他"]
    ch_cols = ["note", "other", "rule", "bg_soft"]   # チャネルは other の濃さで分け、注目する1か所だけブルー
    y0, row_w = 1.65, 2.35
    cx = [ML + row_w + 0.2, 4.4, 6.1, 7.75]       # 各列の左端
    cws = [1.2, 1.5, 1.45, MR - 7.75]
    heads = [("顧客構成比", "%"), ("平均購入単価", "円／回"), ("リピート率¹", "%"), ("購入チャネル構成", "%")]
    for (t, u), x, w in zip(heads, cx, cws):
        top = col_header(s, x, y0, w, t, unit=u)
    _hlegend(s, 0, y0 + 0.3, list(zip(ch_names, ch_cols)), size=12, gap=0.22, right=MR)
    top += 0.06
    avg_h = 0.5
    rh = (6.3 - avg_h - top) / len(segs)
    maxes = [max(sg[1] for sg in segs), max(sg[2] for sg in segs), 100]
    bar_max = [0.62, 0.8, 0.8]
    bh = 0.3
    for r, (name, share, price, rep, chs) in enumerate(segs):
        ry = top + r * rh
        cy = ry + rh / 2
        on = r == focus
        if on:
            box(s, ML + row_w + 0.1, ry + 0.03, MR - ML - row_w - 0.1, rh - 0.06, "", fill="bg_hi")
        row_header(s, ML, ry + 0.06, row_w, rh - 0.12, name, size=12, fill="base")
        vals = [share, price, rep]
        labels = [f"{share}%", f"{price:,}", f"{rep}%"]
        for c in range(3):
            bw = bar_max[c] * vals[c] / maxes[c]
            hot = on and c == 2          # 注目：成分重視層のリピート率
            box(s, cx[c], cy - bh / 2, bw, bh, "", fill="emph" if hot else "rule")
            text(s, cx[c] + bw + 0.06, cy - 0.14, 0.7, 0.28, labels[c], size=12, bold=hot,
                 color="emph" if hot else "text", anchor="m")
        # 100%帯
        xx = cx[3]
        for k, (v, col) in enumerate(zip(chs, ch_cols)):
            sw_ = cws[3] * v / 100
            hot = on and k == 2          # 注目：成分重視層のEC比率
            col = "emph" if hot else col
            dark = col in ("note", "other", "emph")
            box(s, xx, cy - bh / 2, sw_, bh, f"{v}" if sw_ > 0.3 else "", fill=col,
                color="white" if dark else "text", size=12, inset=0, bold=hot,
                line="other" if col == "bg_soft" else None, line_w=0.5)
            xx += sw_
        if r < len(segs) - 1:
            hline(s, cx[0], ry + rh, MR - cx[0], color="rule", wt=0.5, dash=True)
    # 全体平均
    ay = top + len(segs) * rh
    hline(s, ML, ay + 0.02, CW, color="base", wt=1.0)
    acy = ay + avg_h / 2 + 0.02
    text(s, ML, acy - 0.15, row_w, 0.3, avg[0], size=12, bold=True, color="base", anchor="m", align="c")
    for c in range(3):
        _pill(s, cx[c] + 0.38, acy, 0.76, 0.3, avg[c + 1], fill="white", line_c="other")
    xx = cx[3]
    for v, col in zip(avg[4], ch_cols):   # 平均のチャネル構成は、同じ色の100%帯で示す
        sw_ = cws[3] * v / 100
        dark = col in ("note", "other")
        box(s, xx, acy - bh / 2, sw_, bh, f"{v}", fill=col, color="white" if dark else "text", size=12, inset=0,
            line="other" if col == "bg_soft" else None, line_w=0.5)
        xx += sw_


# ------------------------------------------------------------ 3-3 基本形：ウォーターフォール
def _p3_3(deck):
    s = _add(deck, "3-3")
    items = [
        ("ヘアケア（国内）", 30, "高価格帯ラインの投入と、既存品の平均5%の価格改定", "3.1%", 3),
        ("スキンケア（国内）", 15, "敏感肌ブランドの棚拡大と、D2Cでの定期購入の獲得", "2.4%", 3),
        ("東南アジア", 35, "インドネシア・ベトナムで現地代理店と組み、販路を構築", "35%", 1),
        ("メンズ（新規）", 20, "メンズスキンケアを2027年に投入（既存ブランドの派生）", "新規", 2),
    ]
    focus = 2
    total = sum(it[1] for it in items)
    y0 = 1.95
    xr, rw = ML, 2.15
    xw, ww = ML + rw + 0.25, 3.6          # ウォーターフォール列
    xt, wt = xw + ww + 0.3, 3.3           # テキスト列
    xc, wc = xt + wt + 0.3, 1.45          # CAGR
    xm, wm = xc + wc + 0.25, MR - (xc + wc + 0.25)   # 確度
    top = col_header(s, xw, y0, ww, "売上高の増分", unit="億円（2025→30年）")
    col_header(s, xt, y0, wt, "主な施策・前提", unit="2030年までに実施する内容")
    col_header(s, xc, y0, wc, "売上CAGR", unit="%（2025-30年）")
    col_header(s, xm, y0, wm, "確度", unit="4段階")
    # 確度の凡例（右上に、実際のムーンと並べて示す）
    lg = [(4, "高い"), (3, "おおむね見込める"), (2, "前提に不確実性あり"), (1, "不確実性が高い")]
    widths = [0.22 + 0.06 + _tw(t, 12) + 0.08 for _, t in lg]
    lx = MR - sum(widths) - 0.22 * (len(lg) - 1)
    lab = "確度："
    text(s, lx - _tw(lab, 12) - 0.1, 1.6, _tw(lab, 12) + 0.1, 0.26, lab, size=12, bold=True, color="base", anchor="m")
    for (lv, t), wd in zip(lg, widths):
        moon(s, lx + 0.1, 1.73, lv, d=0.2)
        text(s, lx + 0.26, 1.6, wd - 0.26, 0.26, t, size=12, anchor="m")
        lx += wd + 0.22
    top += 0.06
    n = len(items) + 1
    rh = (6.3 - top) / n
    scale = (ww - 0.55) / total
    run = 0
    prev_right = None
    for r in range(n):
        ry = top + r * rh
        cy = ry + rh / 2
        is_total = r == len(items)
        if r == focus:
            box(s, xw, ry + 0.03, MR - xw, rh - 0.06, "", fill="bg_hi")
        if is_total:
            row_header(s, xr, ry + 0.08, rw, rh - 0.16, "合計", fill="base")
            bw = total * scale
            box(s, xw, cy - 0.24, bw, 0.48, f"+{total}", fill="base", size=12, bold=True, inset=0)
            if prev_right is not None:
                line(s, prev_right, prev_y, prev_right, cy - 0.24, color="other", w=0.75, dash=True)
            text(s, xt, ry + 0.08, wt, rh - 0.16, [("2030年の売上高 **510億円**", 0), ("（2025年：410億円）", 0)],
                 size=14, anchor="m")
            _pill(s, xc + wc / 2, cy, 0.9, 0.34, "4.5%", fill="base", color="white", bold=True)
        else:
            name, v, desc, cagr, conf = items[r]
            row_header(s, xr, ry + 0.08, rw, rh - 0.16, name, fill="base", size=14)
            bx = xw + run * scale
            bw = v * scale
            on = r == focus
            box(s, bx, cy - 0.24, bw, 0.48, f"+{v}", fill="emph" if on else "equal",
                color="white" if on else "text", size=12, bold=True, inset=0)
            if prev_right is not None:
                line(s, prev_right, prev_y, prev_right, cy - 0.24, color="other", w=0.75, dash=True)
            prev_right, prev_y = bx + bw, cy + 0.24
            run += v
            text(s, xt, ry + 0.08, wt, rh - 0.16, [(desc, 1)], size=14, anchor="m")
            _pill(s, xc + wc / 2, cy, 0.9, 0.34, cagr, fill="bg_hi" if not on else "white", color="base", bold=on,
                  line_c="other" if on else None)
            moon(s, xm + wm / 2, cy, conf, d=0.34)
        if r < n - 1:
            hline(s, xw, ry + rh, MR - xw, color="other", wt=0.5, dash=True)
    # 縦の基準線
    vline(s, xw, top, 6.3 - top, color="note", wt=1.0)


# ------------------------------------------------------------ 3-4 ヒートマップ
def _p3_4(deck):
    s = _add(deck, "3-4", layout=L5, chart_title="東南アジア主要国のカテゴリ別 市場増分（2025→30年）",
             unit="単位：億円、CAGRは各国の日用品市場全体（2025-30年）")
    cats = ["スキンケア", "メンズ", "ヘアケア", "ボディケア", "オーラルケア"]
    data = [
        ("インドネシア", [420, 310, 180, 90, 60], "9%"),
        ("ベトナム", [350, 260, 120, 70, 40], "11%"),
        ("フィリピン", [230, 120, 140, 60, 50], "8%"),
        ("タイ", [190, 110, 60, 50, 30], "4%"),
        ("マレーシア", [120, 70, 40, 30, 20], "5%"),
        ("シンガポール", [60, 30, 20, 10, 10], "2%"),
    ]
    tot_cagr = "7%"
    _hlegend(s, 0, 1.62, [("300以上", "base"), ("100〜300", "emph2"), ("100未満", "bg_hi")], size=12, right=MR)
    rw = 1.9
    x0 = ML + rw + 0.15
    cw, g = 1.45, 0.06
    xt, wt = x0 + 5 * cw + 4 * g + 0.25, 1.25
    xc, wc = xt + wt + 0.25, MR - (xt + wt + 0.25)
    y0 = 2.25
    for i, c in enumerate(cats):
        _head(s, x0 + i * (cw + g), y0, cw, c, align="c")
    _head(s, xt, y0, wt, "合計", align="c")
    _head(s, xc, y0, wc, "CAGR", align="c")
    top = y0 + 0.5
    n = len(data) + 1
    rh = (6.3 - top) / n
    ch = rh - 0.06

    def lv(v):
        return "high" if v >= 300 else ("mid" if v >= 100 else "low")

    col_tot = [sum(d[1][i] for d in data) for i in range(5)]
    for r, (name, vals, cg) in enumerate(data):
        ry = top + r * rh
        row_header(s, ML, ry, rw, ch, name, size=12)
        for i, v in enumerate(vals):
            heat_cell(s, x0 + i * (cw + g), ry, cw, ch, f"{v:,}", lv(v), size=12)
        box(s, xt, ry, wt, ch, f"{sum(vals):,}", fill="white", line="base", color="text", size=12, bold=True)
        _pill(s, xc + wc / 2, ry + ch / 2, 0.8, min(0.32, ch), cg, fill="white", line_c="other")
    ry = top + len(data) * rh + 0.02
    hline(s, ML, ry - 0.04, CW, color="base", wt=1.0)
    box(s, ML, ry, rw, ch, "合計", fill="white", color="base", size=12, bold=True, align="l", inset=0.1)
    for i, v in enumerate(col_tot):
        box(s, x0 + i * (cw + g), ry, cw, ch, f"{v:,}", fill="white", color="text", size=12, bold=True)
    box(s, xt, ry, wt, ch, f"{sum(col_tot):,}", fill="white", line="base", color="text", size=12, bold=True)
    _pill(s, xc + wc / 2, ry + ch / 2, 0.8, min(0.32, ch), tot_cagr, fill="base", color="white", bold=True)
    # 強調：2国×2カテゴリ
    highlight(s, x0 - 0.04, top - 0.04, 2 * cw + g + 0.08, 2 * rh - 0.06 + 0.08, color="emph")


_OH_POS = {  # 指標のひし形配置（列, 行）。列は半ブロック単位
    "方向性": (1, 0), "説明責任": (0.5, 1), "業績管理": (1.5, 1),
    "外部志向": (0, 2), "リーダー\nシップ": (1, 2), "イノベー\nション": (2, 2),
    "組織能力": (0.5, 3), "モチベー\nション": (1.5, 3), "企業風土": (1, 4),
}
_OH_SCORE = {"方向性": 58, "説明責任": 52, "業績管理": 66, "外部志向": 44, "リーダー\nシップ": 61,
             "イノベー\nション": 41, "組織能力": 70, "モチベー\nション": 63, "企業風土": 55}


def _oh_level(v):
    return "base" if v >= 68 else ("emph2" if v >= 60 else ("equal" if v >= 50 else "bg_hi"))


# ------------------------------------------------------------ 3-5 成績表（評価レンジ）
def _p3_5(deck):
    s = _add(deck, "3-5", source="出所：取引先バイヤーへのアンケート・インタビュー（24名、2026年9月）をもとにした架空のデータ（型の説明用）")
    items = [
        ("商品の品質・機能", 4.3, 3.5, 4.8, ("成分・使用感への評価が高い", "指名買いの源泉として売場で評価")),
        ("物流・納品の精度", 4.1, 3.4, 4.7, ("欠品率0.3%と業界最高水準", "追加発注への対応も早い")),
        ("価格・取引条件", 3.0, 2.1, 3.9, ("値上げへの理解は得られた", "特売条件の見直しには不満が残る")),
        ("情報提供・データ分析", 2.8, 1.6, 3.8, ("POSデータを使った提案が少ない", "担当者による差が大きい")),
        ("売場・販促の提案", 2.1, 1.3, 3.0, ("競合Xに比べ提案の頻度が低い", "本部商談での売場提案が必要")),
    ]
    focus = 4
    y0 = 1.65
    rw = 2.5
    fx, fw = ML + rw + 0.25, 4.3            # 評価軸の枠
    tx = fx + fw + 0.4
    tw_ = MR - tx
    top = col_header(s, ML, y0, rw, "評価項目", unit="平均点の高い順")
    col_header(s, fx, y0, fw, "評価スコア", unit="5段階（1＝不満〜5＝満足）。赤＝3.0未満")
    col_header(s, tx, y0, tw_, "評価コメント", unit="インタビューでの主な指摘")
    # 凡例（評価スコアの見出し行の右側）
    lgx = fx + fw - 2.0
    line(s, lgx, y0 + 0.16, lgx + 0.55, y0 + 0.16, color="base", w=1.25)
    box(s, lgx + 0.24, y0 + 0.04, 0.07, 0.24, "", fill="base")
    text(s, lgx + 0.65, y0 + 0.02, 1.4, 0.28, "平均／最小〜最大", size=12, color="note", anchor="m")

    def X(v):
        return fx + 0.3 + (v - 1) * (fw - 0.6) / 4

    ty = top + 0.02
    for v in range(1, 6):
        text(s, X(v) - 0.3, ty, 0.6, 0.26, str(v), size=12, color="note", align="c", anchor="m")
    ftop = ty + 0.32
    fh = 6.3 - ftop
    for v in (2, 3, 4):
        vline(s, X(v), ftop, fh, color="rule", wt=0.5)
    box(s, fx, ftop, fw, fh, "", fill=None, line="note", line_w=0.75)
    rh = fh / len(items)
    for r, (nm, av, lo, hi, cm) in enumerate(items):
        ry = ftop + r * rh
        cy = ry + rh / 2
        on = r == focus
        row_header(s, ML, ry + 0.1, rw, rh - 0.2, nm, fill="base")
        box(s, fx + 0.02, cy - 0.08, fw - 0.04, 0.16, "", fill="bg_soft")
        col = "neg" if av < 3.0 else "base"   # 基準（3.0）を下回る項目は赤
        line(s, X(lo), cy, X(hi), cy, color=col, w=2.0)
        box(s, X(av) - 0.04, cy - 0.15, 0.08, 0.3, "", fill=col)
        text(s, X(av) - 0.3, cy - 0.44, 0.6, 0.26, f"{av:.1f}", size=12, bold=True, color=col, align="c",
             anchor="m")
        text(s, tx, ry + 0.04, tw_, rh - 0.08, [(cm[0], 1, {"bold": on}), (cm[1], 2)], size=14, anchor="m")
        if r < len(items) - 1:
            hline(s, tx, ry + rh, tw_, color="rule", wt=0.5)


# ------------------------------------------------------------ 3-6 進捗度合い（信号機）・3-7（ムーン）
def _p3_6(deck):
    s = _add(deck, "3-6", source="出所：営業部の週次報告（2026年9月30日時点）をもとにした架空のデータ（型の説明用）")
    y0 = 1.7
    leg_y = 5.55
    cols = [("取引先", ML, 1.3, "l"), ("総合", 2.05, 1.0, "c"), ("価格", 3.15, 0.8, "c"),
            ("新商品", 4.0, 0.9, "c"), ("販促", 4.95, 0.8, "c"), ("状況", 6.0, 3.3, "l"), ("次のアクション", 9.5, MR - 9.5, "l")]
    for t, x, w, al in cols:
        text(s, x, y0, w, 0.3, t, size=14, bold=True, color="base", align=al, anchor="b")
    hline(s, ML, y0 + 0.36, CW, color="base", wt=1.0)
    deals = [
        ("A社", "good", ["good", "good", "ok"], "価格・新商品は合意。販促費の配分だけ残る", "販促費の配分を10/10に最終合意"),
        ("B社", "good", ["good", "ok", "good"], "価格は合意。新商品の棚割が11月の改装待ち", "新商品の棚割を11月の改装で確定"),
        ("C社", "ok", ["good", "ok", "ok"], "価格は合意したが、販促費の上積みを求められている", "販促費の上積み案を10/15に再提案"),
        ("D社", "ok", ["ok", "good", "ok"], "値上げ幅を一度に受け入れられないと回答", "値上げ幅の段階適用を社内で検討"),
        ("E社", "bad", ["bad", "ok", "bad"], "価格・販促とも条件が折り合わず、商談が止まっている", "役員同行で本部商談を再設定"),
    ]
    rtop = y0 + 0.44
    rh = (leg_y - 0.1 - rtop) / len(deals)
    for r, (nm, tot, sig, st, act) in enumerate(deals):
        ry = rtop + r * rh
        cy = ry + rh / 2
        if tot == "bad":
            box(s, cols[1][1] - 0.1, ry + 0.04, MR - cols[1][1] + 0.1, rh - 0.08, "", fill="bg_hi")
        row_header(s, ML, ry + 0.08, 1.3, rh - 0.16, nm, size=14)
        d, g = 0.22, 0.06
        traffic_light(s, cols[1][1] + cols[1][2] / 2 - (3 * d + 2 * g) / 2, cy - d / 2, tot, d=d, gap=g)
        for k, stt in enumerate(sig):
            _, x, w, _ = cols[2 + k]
            signal(s, x + w / 2, cy, stt, d=0.26)
        text(s, cols[5][1], ry + 0.04, cols[5][2], rh - 0.08, st, size=14, anchor="m")
        text(s, cols[6][1], ry + 0.04, cols[6][2], rh - 0.08, act, size=14, anchor="m", bold=(tot == "bad"))
        if r < len(deals) - 1:
            hline(s, cols[1][1], ry + rh, MR - cols[1][1], color="rule", wt=0.5)
    hline(s, ML, leg_y, CW, color="base", wt=0.75)
    text(s, ML, leg_y + 0.1, 1.2, 0.3, "判定基準", size=12, bold=True, color="base", anchor="m")
    lg = [("good", "合意済み、または合意の見込み"), ("warn", "論点が残り、継続して協議中"), ("neg", "難航。条件の再提案が必要")]
    lx = ML + 1.3
    for col, lb in lg:
        box(s, lx, leg_y + 0.16, 0.18, 0.18, "", fill=col, shape="oval")
        text(s, lx + 0.26, leg_y + 0.1, _tw(lb, 12) + 0.1, 0.3, lb, size=12, anchor="m")
        lx += 0.26 + _tw(lb, 12) + 0.45
    text(s, ML + 1.3, leg_y + 0.42, CW - 1.3, 0.28, "総合＝3つの論点の判定のうち、最も悪いものに合わせる", size=12, color="note", anchor="m")


def _p3_7(deck):
    s = _add(deck, "3-7", source="出所：経営企画部の週次報告（2026年9月30日時点）をもとにした架空のデータ（型の説明用）")
    y0 = 1.7
    leg_y = 5.75
    cols = [("施策", ML, 4.1, "l"), ("進捗", 4.75, 0.9, "c"), ("担当", 5.9, 1.6, "l"), ("期限", 7.6, 1.0, "l"), ("状況", 8.8, MR - 8.8, "l")]
    for t, x, w, al in cols:
        text(s, x, y0, w, 0.3, t, size=14, bold=True, color="base", align=al, anchor="b")
    hline(s, ML, y0 + 0.36, CW, color="base", wt=1.0)
    tasks = [
        ("原価上昇分の試算", 4, "経営企画部", "8月末", "完了（年14億円）", False),
        ("改定幅の社内承認", 4, "経営企画部", "9月中旬", "9/12の経営会議で承認", False),
        ("取引先向け説明資料", 4, "営業企画部", "9月末", "完了。全営業に展開済み", False),
        ("新パッケージへの切替", 3, "商品開発部", "10月末", "全商品の7割で切替済み", False),
        ("販促費の再配分", 2, "営業企画部", "10月中旬", "C社・E社の条件が未確定", True),
        ("数量減の影響試算", 2, "経営企画部", "10月中旬", "3〜4%減の前提で試算中", True),
        ("消費者向けの告知", 1, "広報部", "11月初旬", "告知文の案を作成中", False),
        ("PBへの流出の監視", 0, "営業企画部", "10/20〜", "10/20から週次で開始", False),
    ]
    rtop = y0 + 0.44
    rh = (leg_y - 0.1 - rtop) / len(tasks)
    for r, (nm, lvl, who, due, st, late) in enumerate(tasks):
        ry = rtop + r * rh
        cy = ry + rh / 2
        if late:
            box(s, ML, ry + 0.02, CW, rh - 0.04, "", fill="bg_hi")
        num_circle(s, ML + 0.16, cy, r + 1, d=0.28, size=11)
        text(s, ML + 0.4, ry, cols[0][2] - 0.4, rh, nm, size=14, anchor="m", bold=late)
        moon(s, cols[1][1] + cols[1][2] / 2, cy, lvl, d=0.28)
        text(s, cols[2][1], ry, cols[2][2], rh, who, size=14, anchor="m")
        text(s, cols[3][1], ry, cols[3][2], rh, due, size=14, anchor="m")
        text(s, cols[4][1], ry, cols[4][2], rh, st, size=14, anchor="m", bold=late)
        if r < len(tasks) - 1:
            hline(s, ML, ry + rh, CW, color="rule", wt=0.5)
    hline(s, ML, leg_y, CW, color="base", wt=0.75)
    text(s, ML, leg_y + 0.08, 1.2, 0.3, "判定基準", size=12, bold=True, color="base", anchor="m")
    mlab = ["未着手", "25%", "50%", "75%", "完了"]
    mx = ML + 1.3
    for i, lb in enumerate(mlab):
        moon(s, mx + 0.11, leg_y + 0.23, i, d=0.2)
        text(s, mx + 0.28, leg_y + 0.08, _tw(lb, 12) + 0.1, 0.3, lb, size=12, anchor="m")
        mx += 0.3 + _tw(lb, 12) + 0.3
    text(s, ML + 1.3, leg_y + 0.4, CW - 1.3, 0.28, "塗りの割合＝計画したタスクのうち完了した割合。淡い塗りの行＝期限が近く、遅れている施策",
         size=12, color="note", anchor="m")
