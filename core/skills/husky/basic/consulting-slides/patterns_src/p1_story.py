"""p1_story — カテゴリ1「ストーリー・ロジックの流れ」
ケースは全スライド共通：中堅の食品メーカー「当社」（冷凍惣菜が主力、売上850億円、営業利益率2.1%）が、
EC直販への参入と量販店向けSKU削減で、3年後に営業利益率5%への回復を目指す。"""
import sys; sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..'))
from slide_kit import *
import slide_kit as sk

CAT = "ストーリー・ロジックの流れ"
SRC = "出所：架空のデータ（型の説明用）"


PATTERNS = [
    {"id": "1-2", "name": "エグゼクティブサマリー", "category": CAT,
     "layout": "summary", },
    {"id": "1-3", "name": "SCR（3カラム型）", "category": CAT,
     "layout": "message_only", },
    {"id": "1-4", "name": "ケーススタディ・チャーター", "category": CAT,
     "layout": "body（chart_title に事例名）", },
    {"id": "1-5", "name": "2つの箱のつなぎ（前後／空・雨／前提→結論）", "category": CAT,
     "layout": "message_only", },
    {"id": "1-6", "name": "業界に働く力（PEST＋5フォース）", "category": CAT,
     "layout": "message_only", },
    {"id": "1-7", "name": "ロジックツリー／イシューツリー", "category": CAT,
     "layout": "message_only", },
    {"id": "1-7-2", "name": "ロジックツリーを基本形の表で書く", "category": CAT,
     "layout": "message_only", },
]
_P = {p["id"]: p for p in PATTERNS}

MSG = {
    "1-2": "当社はEC直販への参入とSKU削減を並行して進め、3年後に営業利益率を2.1%から5%へ戻すべきである",
    "1-3": "品目の増えすぎが工場の稼働を下げており、下位3割の品目を減らせば年12億円のコストを削れる",
    "1-4": "同業B社は量販店とぶつからない定期便に絞ったことで、3年で直販比率25%・粗利率+9ptを実現した",
    "1-5": "冷凍惣菜ECは高単価でも伸びており、競合が手薄な副菜で参入すれば値下げ競争を避けられる",
    "1-6": "冷凍惣菜業界は価格競争と付加価値型に二極化しつつあり、当社は付加価値型で戦う条件がそろっている",
    "1-7": "営業利益を3年で25億円増やす打ち手を分解すると、EC直販とSKU削減を優先して検討すべきだ",
    "1-7-2": "市場規模と勝ち筋の論点は初期分析を終えたので、本日はEC参入の可否を議論したい",
}


def _notes(pid, extra=None):
    """ノートは 05b_pattern_details.md から作る（解説の正本は05b。ここに文章を書かない）"""
    return pattern_notes(pid, MSG[pid])


def _add(deck, pid, layout, **kw):
    p = _P[pid]
    return deck.add(layout, tracker=f"型 {pid}｜{CAT}｜{p['name']}", message=MSG[pid],
                    notes=_notes(pid, kw.pop("extra", None)), **kw)


# ------------------------------------------------------------ helpers
def _poly(s, pts, fill="bg_hi", line_c=None, line_w=0.75, content="", size=12, color="base", bold=False,
          align="l", anchor="t", margins=(0.08, 0.06, 0.08, 0.06)):
    """任意の多角形（フリーフォーム）＋図形自身のテキスト。pts はインチの絶対座標。margins=(l, t, r, b)"""
    E = 914400
    fb = s.shapes.build_freeform(int(pts[0][0] * E), int(pts[0][1] * E), scale=1.0)
    fb.add_line_segments([(int(px * E), int(py * E)) for px, py in pts[1:]], close=True)
    shp = fb.convert_to_shape()
    if fill:
        shp.fill.solid(); shp.fill.fore_color.rgb = rgb(fill)
    else:
        shp.fill.background()
    if line_c:
        shp.line.color.rgb = rgb(line_c); shp.line.width = Pt(line_w)
    else:
        shp.line.fill.background()
    sk._no_shadow(shp)
    tf = shp.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left, tf.margin_top, tf.margin_right, tf.margin_bottom = (Inches(m) for m in margins)
    tf.vertical_anchor = sk._ANCH[anchor]
    if content:
        write(tf, content, size=size, bold=bold, color=color, align=align)
    return shp


def _arrow_pts(x, y, w, h, d, direction):
    """矢印形の五角形（ホームベース）の頂点。direction: r / l / d / u、d=とがりの深さ"""
    if direction == "r":
        return [(x, y), (x + w - d, y), (x + w, y + h / 2), (x + w - d, y + h), (x, y + h)]
    if direction == "l":
        return [(x + d, y), (x + w, y), (x + w, y + h), (x + d, y + h), (x, y + h / 2)]
    if direction == "d":
        return [(x, y), (x + w, y), (x + w, y + h - d), (x + w / 2, y + h), (x, y + h - d)]
    return [(x + w / 2, y), (x + w, y + d), (x + w, y + h), (x, y + h), (x, y + d)]


def _force(s, x, y, w, h, direction, head, bullets, d=0.28, size=12, fill="bg_hi"):
    """業界に働く力の1要因：矢印形の図形に、見出し（太字）＋ブレットを図形自身に書く"""
    m = {"r": (0.12, 0.1, d + 0.06, 0.08), "l": (d + 0.06, 0.1, 0.12, 0.08),
         "d": (0.12, 0.08, 0.12, d), "u": (0.12, d + 0.02, 0.12, 0.06)}[direction]
    content = [(head, 0, {"bold": True, "color": "base"})] + [(b, 1) for b in bullets]
    return _poly(s, _arrow_pts(x, y, w, h, d, direction), fill=fill, content=content, size=size, color="text",
                 margins=m, anchor="t" if direction != "u" else "t")


def _panel(s, x, y, w, h, head, rows, head_fill="base", head_color="white", body_fill="white", line_c="base",
           size=14, head_h=0.42, rule_x=(0.15, 0.15)):
    """見出し帯＋本文枠の箱（From-To・空雨・ホームベース右側）。
    rows=[[("主張",1),("根拠",2)], ...] を同じ高さの行に置き、行の間に薄い罫線を引く（左右の箱で行がそろう）"""
    box(s, x, y, w, head_h, head, fill=head_fill, color=head_color, size=size, bold=True, align="l", inset=0.15)
    box(s, x, y + head_h, w, h - head_h, "", fill=body_fill, line=line_c, line_w=1.0)
    _rows(s, x, y + head_h, w, h - head_h, rows, size=size, rule_x=rule_x)


def _rows(s, x, y, w, h, rows, size=14, rule_x=(0.15, 0.15), pad=0.06):
    rh = (h - 2 * pad) / len(rows)
    for i, r in enumerate(rows):
        ry = y + pad + i * rh
        box(s, x + 0.03, ry, w - 0.06, rh, r, fill=None, color="text", size=size, align="l", anchor="m", inset=0.15,
            space=2)
        if i < len(rows) - 1:
            hline(s, x + rule_x[0], ry + rh, w - rule_x[0] - rule_x[1], color="rule", wt=0.5)


def _spacing(shp, by_level, first=None):
    """段落前の余白を階層ごとに設定（pt）。first=先頭段落の余白"""
    for i, p in enumerate(shp.text_frame.paragraphs):
        v = by_level.get(p.level, 0)
        if i == 0 and first is not None:
            v = first
        p.space_before = Pt(v)


def _kpi(s, x, y, w, h, big, small, fill="bg_hi"):
    """列の下に置く数字の箱（大きな数字＋小さな説明）"""
    b = box(s, x, y, w, h, [(big, 0, {"bold": True, "color": "base"}), (small, 0, {"color": "note"})], fill=fill,
            size=12, align="c", anchor="m", inset=0.08)
    for r in b.text_frame.paragraphs[0].runs:
        r.font.size = Pt(16)
    return b


def _bracket(s, px, py, cx, cys, color="note", w=0.75, stub=None):
    """ツリーの枝：親の右端(px,py)から子の左端(cx, cy_i)へカギ線で分岐"""
    mx = px + (cx - px) * (stub if stub else 0.5)
    line(s, px, py, mx, py, color=color, w=w)
    if len(cys) > 1:
        line(s, mx, min(cys), mx, max(cys), color=color, w=w)
    for cy in cys:
        line(s, mx, cy, cx, cy, color=color, w=w)


# ------------------------------------------------------------ build
def build(deck):
    _p1_2(deck)
    _p1_3(deck)
    _p1_4(deck)
    _p1_5(deck)
    _p1_6(deck)
    _p1_7(deck)
    _p1_7_2(deck)


def _p1_2(deck):
    s = _add(deck, "1-2", "summary", source=SRC)
    x, y, w, h = s.zone("body")
    text(s, x, y + 0.05, w, h - 0.05, [
        # 各行は本文のタイトルに対応させ、主文1本＋同じ階層の詳細2本で書く。構造の名前（【現状】など）は書かない
        ("当社の営業利益率は5年で4.3%から2.1%に半減し、同業平均4.8%を大きく下回る", 1),
        ("原材料費が5年で18%上がった一方、量販店向けは価格転嫁が半分にとどまり、粗利が6pt低下した", 2),
        ("売上の72%を上位3チェーンに頼っており、価格交渉力が弱い", 2),
        ("**EC直販への参入と、量販店向けの品目の絞り込みを並行して進め、3年後に営業利益率を5%へ戻す**", 1),
        ("冷凍惣菜の製造技術を生かし、共働き世帯向けのEC直販（定期便）に参入する", 2),
        ("冷凍惣菜のEC市場は年12%で伸び、2028年に1,700億円に達する", 3),
        ("競合が手薄な副菜・汁物に絞れば、直販で粗利率45%を確保できる", 3),
        ("量販店向けの品目を3割減らし、工場の稼働率を62%から80%に上げる", 2),
        ("段取り替えと在庫の削減で年12億円のコストを削り、営業利益率を1.4pt押し上げる", 3),
        ("EC直販は顧客獲得費が先行し、単年黒字化は参入3年目になる", 3),
        ("来月の経営会議で、首都圏2万世帯のパイロットと初期投資6.5億円の承認を得る", 1),
        ("営業本部から専任5名を出し、社長直轄のEC推進室を4月に立ち上げる", 2),
        ("パイロット開始から6か月後に、継続率60%以上を条件に全国展開を判断する", 2),
    ], size=16)
    _spacing(s.shapes[-1], {1: 14, 2: 3, 3: 3}, first=0)


def _p1_3(deck):
    s = _add(deck, "1-3", "message_only", source=SRC)
    heads = ["Situation（現状）", "Complication（課題）", "Resolution（解決策）"]
    bodies = [
        [("量販店の要望に応えるうちに、品目数が5年で1.6倍の480品目に増えた", 1),
         ("チェーンごとの専用規格が全体の4割", 2),
         ("新商品は年60品目を出すが、廃止は年15品目のみ", 2),
         ("売上の80%は上位20%の品目が稼いでいる", 1),
         ("下位30%の品目の売上は全体の4%", 2)],
        [("品目が多いほど段取り替えが増え、工場の稼働率は62%まで落ちた", 1),
         ("1ラインあたりの段取り替えは1日平均6回", 2),
         ("同業平均の稼働率は78%", 2),
         ("少量品目の在庫と廃棄も膨らんでいる", 1),
         ("在庫日数は5年で21日から34日に増加", 2),
         ("廃棄損は年4億円", 2)],
        [("下位30%（約140品目）を廃止・統合する", 1),
         ("チェーン専用規格は共通規格に寄せる", 2),
         ("取引条件は上位3チェーンと個別に合意する", 2),
         ("年12億円のコストを削減できる", 1),
         ("段取り替え減で8億円、在庫・廃棄減で4億円", 2),
         ("工場稼働率は80%に回復する見込み", 2)],
    ]
    kh = 0.95
    cw = columns_with_arrows(s, ML, 1.7, CW, 4.6 - kh - 0.15, heads, bodies, size=14)
    # 段落の間隔を少し広げて読みやすくする
    for shp in s.shapes:
        if shp.has_text_frame and shp.text_frame.text.startswith(("量販店の要望", "品目が多い", "下位30%")):
            _spacing(shp, {1: 12, 2: 4}, first=0)
    # 各列の下に、その列を一言で表す数字
    kpis = [("480品目", "品目数（5年で1.6倍）"), ("稼働率62%", "同業平均は78%"), ("年12億円", "コスト削減（稼働率は80%へ）")]
    gap = 0.55
    for i, (bg, sm) in enumerate(kpis):
        _kpi(s, ML + i * (cw + gap), BODY_BOTTOM - kh, cw, kh, bg, sm)
        if i < 2:
            vx = ML + i * (cw + gap) + cw + gap / 2
            vline(s, vx, BODY_BOTTOM - kh - 0.2, kh + 0.2, color="rule")


def _p1_4(deck):
    s = _add(deck, "1-4", "body", source="出所：架空の事例（型の説明用）",
             chart_title="事例：同業B社の冷凍惣菜の定期便への参入（2021〜24年）")
    x, y, w, h = s.zone("content")
    # 企業ロゴの代わりの企業名ラベル（右上）
    box(s, MR - 2.7, 1.55, 2.7, 0.4, "B社｜中堅の冷凍食品メーカー", fill="white", color="base", size=12, bold=True,
        line="base", line_w=0.75)
    heads = ["前提・背景", "打ち手（何が面白いか）", "インパクト・学び"]
    subs = ["何が課題だったか／なぜ当社に関係するか", "何をしたか／どこを工夫したか", "結果の数字／成否／当社への学び"]
    bodies = [
        [("B社は売上600億円で、当社と同じく量販店向けが売上の8割を占めていた", 1),
         ("原材料高で2020年の営業利益率は1.5%まで低下", 2),
         ("量販店のPB化で、自社ブランドの棚が縮小", 2),
         ("直販に出れば量販店との関係が悪化すると、社内に強い反対があった", 1),
         ("当社が直面する論点と同じ", 2)],
        [("売り場ではなく「毎日の献立の悩み」を起点に、1週間分の副菜を届ける定期便に絞った", 1),
         ("量販店にない1〜2人前・高価格帯だけを扱い、売り場とぶつからない品ぞろえにした", 1),
         ("量販店にはPBの製造受託を増やし、関係を保った", 2),
         ("業務用ラインを夜間に転用し、設備投資をほぼゼロに抑えた", 1),
         ("解約理由を毎週分析し、3か月でメニューの4割を入れ替えた", 1)],
        [("3年で直販比率が5%から25%に上がり、全社の粗利率は9pt改善した", 1),
         ("定期便の12か月継続率は68%", 2),
         ("顧客獲得費は2年で回収", 2),
         ("量販店向けの売上は減らず、PB受託で逆に8%伸びた", 1),
         ("学び：売り場とぶつからない商品設計が成否を分ける", 1),
         ("当社もEC専用の品目設計を参入の前提条件にすべき", 2)],
    ]
    gap = 0.55
    n = 3
    cw = (w - gap * (n - 1)) / n
    for i in range(n):
        cx = x + i * (cw + gap)
        top = col_header(s, cx, y, cw, heads[i], unit=subs[i], color="emph" if i == 1 else "base")
        if i == 1:
            b = box(s, cx, top + 0.06, cw, y + h - top - 0.06, bodies[i], fill="bg_hi", color="text", size=14,
                    align="l", anchor="t", inset=0.12, space=8)
        else:
            text(s, cx, top + 0.12, cw, y + h - top - 0.12, bodies[i], size=14, space=8)
        if i < n - 1:
            circle_arrow(s, cx + cw + gap / 2, top - 0.1)
            vline(s, cx + cw + gap / 2, top + 0.15, y + h - top - 0.15, color="rule")


def _p1_5(deck):
    s = _add(deck, "1-5", "message_only", source=SRC)
    y, h = 1.7, 3.45
    aw = 0.9
    pw = (CW - aw) / 2
    fact = [[("**【市場】**冷凍惣菜のEC市場は年12%で伸びている", 1), ("2023年960億円→2028年1,700億円の見込み", 2)],
            [("**【顧客】**EC購入者の平均単価は店頭の1.8倍", 1), ("購入理由の1位は「調理の手間が省ける」", 2)],
            [("**【競合】**競合X・Yの品ぞろえは7割が主菜", 1), ("副菜・汁物はどの社も20品目未満", 2)],
            [("**【当社】**試食調査で当社の副菜は食感の評価が首位", 1), ("競合Xの1.4倍の評価", 2)]]
    impl = [[("**【市場】**量販店の縮小を補える成長市場である", 1), ("5%取れば2028年に売上85億円になる", 2)],
            [("**【顧客】**価格より手間の削減に払う層がいる", 1), ("値下げではなく付加価値で戦える", 2)],
            [("**【競合】**副菜・汁物は空白地帯である", 1), ("主菜で正面から戦わず、副菜から入れる", 2)],
            [("**【当社】**副菜の強みをそのまま商品にできる", 1), ("新たな設備投資を抑えて参入できる", 2)]]
    _panel(s, ML, y, pw, h, "空（ファクト）：何が起きているか", fact, head_fill="other", line_c="other")
    _panel(s, ML + pw + aw, y, pw, h, "雨（意味合い）：だから何が言えるか", impl, body_fill="bg_hi")
    cx, cy, tw, th = ML + pw + aw / 2, y + 0.42 + (h - 0.42) / 2, 0.42, 2.8
    tri = box(s, cx - th / 2, cy - tw / 2, th, tw, "", fill="base", shape="triangle")
    tri.rotation = 90
    # 同じ形で使える3つのつなぎ（見出しの言葉を替えるだけ）
    by = y + h + 0.15
    text(s, ML, by, CW, 0.3, "同じ形のまま、左右の見出しを替えれば3つのつなぎに使える", size=12, bold=True, color="base", anchor="m")
    kinds = [("前後の変化", "いままで", "これから"),
             ("ファクト→意味合い", "空（ファクト）", "雨（意味合い）"),
             ("前提→結論", "前提・背景", "分析結果・結論")]
    g = 0.25
    kw = (CW - 2 * g) / 3
    for i, (nm, a, b) in enumerate(kinds):
        x = ML + i * (kw + g)
        yy = by + 0.3
        text(s, x, yy, kw, 0.26, nm, size=12, bold=True, color="note", anchor="m")
        bw = (kw - 0.36) / 2
        box(s, x, yy + 0.3, bw, 0.36, a, fill="other", color="white", size=12, bold=True, inset=0.04)
        t = box(s, x + bw + 0.09, yy + 0.3 + 0.07, 0.18, 0.22, "", fill="base", shape="triangle")
        t.rotation = 90
        box(s, x + bw + 0.36, yy + 0.3, bw, 0.36, b, fill="base", color="white", size=12, bold=True, inset=0.04)


def _p1_6(deck):
    s = _add(deck, "1-6", "message_only", source=SRC)
    _forces_diagram(s, ML, 1.6, CW, 4.7, full=True)


def _forces_diagram(s, x0, y0, W, H, full=True):
    """業界に働く力（PEST＋5フォース）。full=False で見出しだけの縮小図"""
    sz = 12
    lab_h = 0.3 if full else 0.0
    ow = 2.55 if full else W * 0.2           # 業界外の列幅
    og = 0.2 if full else 0.08               # 業界外と枠のすき間
    fx, fy = x0 + ow + og, y0 + lab_h + 0.05
    fw, fh = W - 2 * (ow + og), H - lab_h - 0.05
    dd = 0.28 if full else 0.14
    if full:
        text(s, x0, y0, ow, lab_h, "業界外", size=sz, bold=True, color="note", anchor="b")
        text(s, fx, y0, fw, lab_h, "業界内", size=sz, bold=True, color="base", anchor="b")
        text(s, fx + fw + og, y0, ow, lab_h, "業界外", size=sz, bold=True, color="note", anchor="b", align="r")
    box(s, fx, fy, fw, fh, "", fill=None, line="base", line_w=1.0)
    # 業界外の4要因（内向きの矢印）
    oh = fh / 2 - (0.12 if full else 0.05)
    outer = [
        ("r", x0, fy, "政策（Policy）", ["原料原産地の表示ルールが厳格化", "物流の残業規制で配送費が上昇", "食品ロス削減の努力義務"], "政策"),
        ("r", x0, fy + fh - oh, "技術（Technology）", ["急速冷凍の普及で品質差が縮小", "定期便の受注・物流基盤が安価に", "需要予測による在庫の削減"], "技術"),
        ("l", fx + fw + og, fy, "経済（Economy）", ["原材料・エネルギー価格が高止まり", "円安で輸入原料が5年で+18%", "人件費が年3%増加"], "経済"),
        ("l", fx + fw + og, fy + fh - oh, "社会（Society）", ["共働き世帯が1,300万世帯に増加", "少量・健康志向の高まり", "食品ロスへの関心"], "社会"),
    ]
    for dr, ox, oy, head, bl, short in outer:
        if full:
            _force(s, ox, oy, ow, oh, dr, head, bl, d=dd, size=sz)
        else:
            _poly(s, _arrow_pts(ox, oy, ow, oh, dd, dr), fill="bg_hi", content=short, size=sz, bold=True,
                  align="c", anchor="m", margins=(0.02, 0.02, 0.02, 0.02))
    # 業界内の5要因
    pad = 0.12 if full else 0.05
    tw, th = (fw * 0.44, 1.2) if full else (fw * 0.34, fh * 0.26)
    sw, sh = (fw * 0.29, 1.45) if full else (fw * 0.2, fh * 0.34)
    cxm = fx + fw / 2
    cym = fy + fh / 2
    inner = [
        ("d", cxm - tw / 2, fy + pad, tw, th, "競合・新規参入", ["大手が冷凍惣菜を強化", "外食・新興企業が直販で参入"], "競合"),
        ("u", cxm - tw / 2, fy + fh - pad - th, tw, th, "代替品", ["ミールキット・宅配弁当", "スーパーの総菜売場の拡充"], "代替品"),
        ("r", fx + pad, cym - sh / 2, sw, sh, "サプライヤー", ["鶏肉・野菜の調達先が寡占化", "包材の値上げ"], "仕入先"),
        ("l", fx + fw - pad - sw, cym - sh / 2, sw, sh, "顧客", ["量販店はPB化で値下げを要求", "消費者は時短に高い単価を払う"], "顧客"),
    ]
    for dr, ix, iy, iw, ih, head, bl, short in inner:
        if full:
            _force(s, ix, iy, iw, ih, dr, head, bl, d=0.22, size=sz)
        else:
            _poly(s, _arrow_pts(ix, iy, iw, ih, 0.08, dr), fill="bg_hi", content=short, size=sz, bold=True,
                  align="c", anchor="m", margins=(0.02, 0.02, 0.02, 0.02))
    # 中心：業界の競争状態
    gx1 = fx + pad + sw + 0.1
    gx2 = fx + fw - pad - sw - 0.1
    ew = gx2 - gx1
    eh = 1.2 if full else fh * 0.28
    content = ([("業界の競争状態", 0, {"bold": True}), ("価格競争と", 0), ("付加価値型に二極化", 0)]
               if full else "競争状態")
    box(s, gx1, cym - eh / 2, ew, eh, content, fill="base", color="white", size=sz, bold=not full, shape="oval",
        inset=0.1 if full else 0)


def _p1_7(deck):
    s = _add(deck, "1-7", "message_only", source=SRC)
    X = [ML, 3.35, 5.85, 8.85]
    Wd = [2.45, 2.1, 2.55, MR - 8.85]
    hdr = ["問い（イシュー）", "第1階層", "第2階層", "第3階層（打ち手）"]
    top = 1.6
    for i in range(4):
        tb = col_header(s, X[i], top, Wd[i], hdr[i], size=14)
    y0, y1 = tb + 0.1, 6.30
    tree = [
        ("売上を増やす", [
            ("量販店での販売を伸ばす", ["売れ筋の棚を増やす", "PBの製造受託を増やす"]),
            ("新しい販路を開く", ["EC直販（定期便）に参入する", "外食・中食向けに業務用を広げる"]),
            ("単価を上げる", ["原材料高を価格に転嫁する", "高付加価値品の構成比を上げる"]),
        ]),
        ("コストを減らす", [
            ("原材料費を下げる", ["調達先を複線化する", "配合・規格を見直す"]),
            ("製造費を下げる", ["品目を3割減らし段取り替えを減らす", "2工場の生産を1工場に集約する"]),
            ("物流・販売費を下げる", ["同業と共同配送する", "特売の販促費を見直す"]),
        ]),
    ]
    focus = {"EC直販（定期便）に参入する", "品目を3割減らし段取り替えを減らす"}
    leaves = sum(len(l3) for _, l2s in tree for _, l3 in l2s)
    lh = (y1 - y0) / leaves
    nh = min(lh - 0.04, 0.34)
    k = 0
    l1_cy = []
    for l1, l2s in tree:
        l2_cy = []
        for l2, l3s in l2s:
            cys = []
            for l3 in l3s:
                cy = y0 + (k + 0.5) * lh
                on = l3 in focus
                box(s, X[3], cy - nh / 2, Wd[3], nh, l3, fill="bg_hi" if on else None, color="base" if on else "text",
                    size=14, bold=on, align="l", inset=0.1)
                cys.append(cy)
                k += 1
            c2 = sum(cys) / len(cys)
            box(s, X[2], c2 - nh / 2, Wd[2], nh, l2, fill=None, color="text", size=14, align="l", inset=0.1)
            _bracket(s, X[2] + Wd[2], c2, X[3], cys)
            l2_cy.append(c2)
        c1 = sum(l2_cy) / len(l2_cy)
        box(s, X[1], c1 - nh / 2, Wd[1], nh, l1, fill=None, color="text", size=14, bold=True, align="l", inset=0.1)
        _bracket(s, X[1] + Wd[1] - 0.25, c1, X[2], l2_cy)
        l1_cy.append(c1)
    cq = sum(l1_cy) / len(l1_cy)
    box(s, X[0], cq - 0.7, Wd[0], 1.4, "当社の営業利益を3年で25億円増やすには、何をすべきか", fill="base", color="white",
        size=14, bold=True, align="l", inset=0.15)
    _bracket(s, X[0] + Wd[0], cq, X[1], l1_cy)
    box(s, X[0], 6.0, 0.18, 0.18, "", fill="bg_hi", line="base", line_w=0.5)
    text(s, X[0] + 0.28, 5.96, 2.4, 0.26, "優先して検討する打ち手", size=12, anchor="m")


def _p1_7_2(deck):
    s = _add(deck, "1-7-2", "message_only", source=SRC)
    gw = 2.0
    cols = [("検証すべき論点", 3.0), ("初期仮説", 3.05), ("主な分析", 2.45), ("進捗", 1.43)]
    g = 0.1
    xs = []
    xx = ML + gw + g
    for _, cw in cols:
        xs.append(xx)
        xx += cw + g
    top = 1.6
    for (t, cw), cx in zip(cols, xs):
        hb = col_header(s, cx, top, cw, t, size=14)
    groups = [
        ("A", "【市場】EC直販に十分な市場はあるか", [
            ("A1", "冷凍惣菜ECは2030年までにどこまで伸びるか", "年12%で伸び、2030年に2,100億円に達する", "購入世帯数×単価で市場規模を推計", 4, "完了", True),
            ("A2", "どの顧客層が高単価を許容するか", "都市部の共働き世帯が中心で、手間の削減に払う", "消費者調査（n=2,000）", 3, "初期分析済", True)]),
        ("B", "【勝ち筋】当社は競合に勝てるか", [
            ("B1", "顧客が定期便を選ぶ決め手は何か", "味よりも「献立を考えなくてよい」ことが決め手", "購入者インタビュー（20人）", 3, "初期分析済", True),
            ("B2", "当社の副菜は競合より優位か", "食感で優位だが、品ぞろえの幅で劣る", "試食調査・品ぞろえ比較", 2, "分析中", False)]),
        ("C", "【収益性】投資に見合うか", [
            ("C1", "3年目に単年で黒字化できるか", "継続率60%を超えれば3年目に黒字化できる", "収支シミュレーション", 1, "準備中", False),
            ("C2", "量販店との関係をどう保つか", "EC専用の品目に絞れば売り場とぶつからない", "上位3チェーンへの聞き取り", 0, "11月着手", False)]),
    ]
    y0, y1 = hb + 0.08, 6.02
    nrow = sum(len(g_[2]) for g_ in groups)
    rh = (y1 - y0 - 0.1 * (len(groups) - 1)) / nrow
    yy = y0
    for gi, (gid, gname, rows) in enumerate(groups):
        gh = rh * len(rows)
        row_header(s, ML, yy + 0.03, gw, gh - 0.06, f"{gid}  {gname}", size=12)
        for ri, (rid, q, hyp, ana, lv, st, shared) in enumerate(rows):
            ry = yy + ri * rh
            if shared:
                box(s, xs[0], ry + 0.03, MR - xs[0], rh - 0.06, "", fill="bg_hi")
            num_circle(s, xs[0] + 0.2, ry + rh / 2, rid, d=0.36, size=11)
            text(s, xs[0] + 0.45, ry + 0.03, cols[0][1] - 0.45, rh - 0.06, q, size=12, anchor="m")
            text(s, xs[1], ry + 0.03, cols[1][1], rh - 0.06, [(hyp, 1)], size=12, anchor="m")
            text(s, xs[2], ry + 0.03, cols[2][1], rh - 0.06, [(a, 1) for a in ana.split("\n")], size=12, anchor="m")
            moon(s, xs[3] + 0.18, ry + rh / 2, lv, d=0.28)
            text(s, xs[3] + 0.4, ry + 0.03, cols[3][1] - 0.4, rh - 0.06, st, size=12, anchor="m")
            if ri < len(rows) - 1:
                hline(s, xs[0], ry + rh, MR - xs[0], color="rule", dash=True)
        yy += gh + 0.1
    # 凡例
    ly = 6.08
    box(s, ML, ly + 0.03, 0.16, 0.16, "", fill="bg_hi")
    text(s, ML + 0.24, ly - 0.02, 3.2, 0.26, "本日、初期分析の結果を共有する論点", size=12, anchor="m")
    lx = 4.6
    text(s, lx, ly - 0.02, 1.3, 0.26, "進捗の目安：", size=12, color="note", anchor="m")
    mx = lx + 1.3
    for i, lb in enumerate(["未着手", "準備中", "分析中", "初期分析済", "完了"]):
        moon(s, mx + 0.1, ly + 0.11, i, d=0.2)
        tw = 0.18 * len(lb) + 0.1
        text(s, mx + 0.27, ly - 0.02, tw, 0.26, lb, size=12, anchor="m")
        mx += 0.27 + tw + 0.3
