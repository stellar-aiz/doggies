import sys; sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..'))
import math
from slide_kit import *

# ケース：架空の中堅食品スーパー「当社」（県内120店・会員85万人）の変革プロジェクト
SRC = "出所：架空のデータ（型の説明用）"
LAY = "message_only"

PATTERNS = [
    {"id": "3-8", "name": "矢羽（たて）", "category": "2次元の比較（定性）",
     "layout": LAY, },
    {"id": "3-9", "name": "矢羽（横）", "category": "2次元の比較（定性）",
     "layout": LAY, },
    {"id": "3-10", "name": "ホップ・ステップ・ジャンプ", "category": "2次元の比較（定性）",
     "layout": LAY, },
    {"id": "3-11", "name": "ピラミッド", "category": "2次元の比較（定性）",
     "layout": LAY, },
    {"id": "3-12", "name": "同心円", "category": "2次元の比較（定性）",
     "layout": LAY, },
    {"id": "3-13", "name": "競合ベンチマーク表", "category": "2次元の比較（定性）",
     "layout": LAY, },
    {"id": "6-1", "name": "体制図", "category": "体制図",
     "layout": LAY, },
    {"id": "6-2", "name": "プロフィール", "category": "体制図",
     "layout": LAY, },
]

MSG = {
    "3-8": "販促6業務のうち企画と効果検証を今年度中に内製化し、代理店への依存を減らしてPDCAを自社で回す",
    "3-9": "在庫最適化は6か月かけて段階的に進め、7月の3店舗パイロットで効果を確かめてから全120店へ展開する",
    "3-10": "PB改革は3年かけて段階的に進め、2028年度にPB売上比率を現状の8%から25%まで引き上げる",
    "3-11": "上位5%のロイヤル顧客が売上の35%を占めるため、優良顧客をロイヤル層へ引き上げる施策を最優先にする",
    "3-12": "まずアプリ会員のコア顧客12万人で来店頻度を高め、その成功モデルを既存会員85万人へ広げる",
    "3-13": "当社は生鮮の品質で競合を上回るが、価格とデジタル接点で劣るため、アプリ強化を最優先で進める",
    "6-1": "社長を委員長とするDX推進委員会の下、経営企画部の事務局が部門横断のWGを束ね、週次で進捗を管理する",
    "6-2": "経営企画・営業・生産・情報システムの中核メンバー4名が兼務で参画し、部門をまたぐ課題を現場の業務まで落とし込む",
}


def _notes(pid, extra=None):
    """ノートは 05b_pattern_details.md から作る（解説の正本は05b。ここに文章を書かない）"""
    return pattern_notes(pid, MSG[pid])


def _add(deck, pid, source=SRC, footnote=None):
    p = next(x for x in PATTERNS if x["id"] == pid)
    return deck.add(p["layout"], tracker=f"型 {p['id']}｜{p['category']}｜{p['name']}", message=MSG[pid],
                    source=source, footnote=footnote, notes=_notes(pid))


def build(deck):
    _p3_8(deck)
    _p3_9(deck)
    _p3_10(deck)
    _p3_11(deck)
    _p3_12(deck)
    _p3_13(deck)
    _p6_1(deck)
    _p6_2(deck)


# ============================================================ helpers
def _poly(s, pts, fill="base", line_c=None, content="", color="white", size=14, bold=True, align="c", anchor="m",
          closed=True, line_w=0.75, inset=0.06):
    """多角形（フリーフォーム）。pts はインチ座標。テキストは図形自身に書く"""
    fb = s.shapes.build_freeform(Inches(pts[0][0]), Inches(pts[0][1]), scale=1.0)
    fb.add_line_segments([(Inches(x), Inches(y)) for x, y in pts[1:]], close=closed)
    shp = fb.convert_to_shape()
    if fill:
        shp.fill.solid(); shp.fill.fore_color.rgb = rgb(fill)
    else:
        shp.fill.background()
    if line_c:
        shp.line.color.rgb = rgb(line_c); shp.line.width = Pt(line_w)
    else:
        shp.line.fill.background()
    spPr = shp._element.spPr
    if spPr.find(qn("a:effectLst")) is None:
        spPr.append(spPr.makeelement(qn("a:effectLst"), {}))
    st = shp._element.find(qn("p:style"))
    if st is not None:
        shp._element.remove(st)
    tf = shp.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = Inches(inset)
    tf.margin_top = tf.margin_bottom = Inches(0.04)
    tf.vertical_anchor = {"t": MSO_ANCHOR.TOP, "m": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}[anchor]
    if content != "":
        write(tf, content, size=size, bold=bold, color=color, align=align)
    return shp


def _margins(shp, l=None, r=None, t=None, b=None):
    tf = shp.text_frame
    if l is not None: tf.margin_left = Inches(l)
    if r is not None: tf.margin_right = Inches(r)
    if t is not None: tf.margin_top = Inches(t)
    if b is not None: tf.margin_bottom = Inches(b)
    return shp


def _first_para_size(shp, size):
    """1段落目（見出し）だけ文字サイズを変える（見出し14＋本文12を1つの図形に書くため）"""
    for r in shp.text_frame.paragraphs[0].runs:
        r.font.size = Pt(size)
    return shp


def _legend_h(s, x, y, items, step=1.25, size=12):
    """横並びの凡例 items=[(ラベル, 色)]"""
    for i, (lb, col) in enumerate(items):
        xx = x + i * step
        box(s, xx, y + 0.06, 0.16, 0.16, "", fill=col, line="other" if col == "white" else None)
        text(s, xx + 0.22, y, step - 0.25, 0.28, lb, size=size, anchor="m")


# ============================================================ 3-8 矢羽（たて）
def _p3_8(deck):
    s = _add(deck, "3-8")
    stages = ["調査・戦略立案", "販促企画", "制作", "媒体手配", "店頭実施", "効果検証"]
    tasks = [
        ["ID-POSによる顧客・商圏の分析", "年間の販促テーマと予算配分の決定"],
        ["週次チラシの目玉商品・売価の決定", "アプリクーポンの配信設計"],
        ["チラシ・POP・アプリ画面の制作", "商品撮影・原稿作成・校正"],
        ["新聞折込・ポスティングの手配", "デジタル広告の出稿・入札管理"],
        ["売場づくり・POP掲出の指示", "店舗スタッフへの施策の伝達"],
        ["施策別の売上・粗利効果の測定", "次回企画への反映（PDCA）"],
    ]
    # (開始段, 終了段, 担い手, 文言)
    cols = [
        ("現状", [(0, 0, "mix", "テーマのみ本部で決め、詳細は代理店任せ"),
                  (1, 3, "agency", "企画から媒体手配まで代理店へ一括発注（費用内訳は不透明）"),
                  (4, 4, "own", "各店が個別に対応"),
                  (5, 5, "agency", "代理店の報告書のみ（効果は不明瞭）")]),
        ("今年度の目指す姿", [(0, 1, "own", "本部販促部が主導し、企画までを内製化"),
                          (2, 2, "mix", "デザインは代理店、原稿は当社"),
                          (3, 3, "agency", "代理店へ依頼（相見積で単価を削減）"),
                          (4, 4, "own", "本部が売場指示書を統一"),
                          (5, 5, "own", "ID-POSで自社分析")]),
        ("3年後の目指す姿", [(0, 1, "own", "データに基づき当社が精緻に企画・予算配分"),
                          (2, 3, "mix", "定型制作は内製化し、媒体は当社が直接発注"),
                          (4, 5, "own", "店頭実行から効果検証までを当社で一貫運用")]),
    ]
    fills = {"own": ("base", "white"), "mix": ("equal", "base"), "agency": ("other", "white")}

    # 上段：役割分担のグループ見出し＋凡例
    gx = 6.4
    text(s, gx, 1.6, 2.6, 0.28, "当社と代理店の役割分担", size=14, bold=True, color="base", anchor="m")
    _legend_h(s, 9.0, 1.6, [("当社", "base"), ("分業", "equal"), ("代理店", "other")], step=1.28)
    top = col_header(s, 0.5, 1.95, 1.5, "業務の段階", size=14)
    col_header(s, 2.15, 1.95, 4.1, "主な業務内容", size=14)
    cw, cg = 2.09, 0.08
    for i, (hd, _) in enumerate(cols):
        col_header(s, gx + i * (cw + cg), 1.95, cw, hd, size=14)
    y0, y1 = top + 0.08, 6.25
    rows = chevrons_v(s, 0.5, y0, 1.5, y1 - y0, stages, size=12, gap=0.07)
    for (ry, rh), tk in zip(rows, tasks):
        text(s, 2.15, ry, 4.1, rh, [(t, 1) for t in tk], size=12, anchor="m")
    for i, (_, segs) in enumerate(cols):
        cx = gx + i * (cw + cg)
        for a, b, who, tx in segs:
            ya = rows[a][0]
            yb = rows[b][0] + rows[b][1]
            f, c = fills[who]
            box(s, cx, ya, cw, yb - ya, tx, fill=f, color=c, size=12, align="l", anchor="m", inset=0.1)
    # 今年度の列を強調
    hx = gx + (cw + cg) - 0.04
    highlight(s, hx, 1.95, cw + 0.08, y1 - 1.95 + 0.03, color="emph")


# ============================================================ 3-9 矢羽（横）
def _p3_9(deck):
    s = _add(deck, "3-9")
    phases = [["現状把握", "4月"], ["要因分析", "5月"], ["施策設計", "6月"], ["パイロット", "7月"], ["全店展開", "8〜9月"],
              ["定着化", "10月〜"]]
    lx, lw = 0.5, 1.25
    cx0 = 1.95
    chev = chevrons(s, cx0, 1.62, MR - cx0, 0.68, phases, size=14, highlight=3, gap=0.05)
    labels = ["目的", "やること", "成果物", "担当"]
    heights = [0.8, 1.35, 0.8, 0.8]
    cells = [
        ["欠品・廃棄の実態を定量的に把握", "欠品・廃棄の真因を特定", "発注・補充ルールを再設計",
         "3店舗で効果を検証", "全120店へ新ルールを展開", "改善を日常業務に定着"],
        [["120店×全商品の在庫データを収集", "店長20名にヒアリング"],
         ["カテゴリ別に要因を分解", "発注精度と陳列の影響を検証"],
         ["自動発注の係数を見直し", "日配品の発注ルールを策定"],
         ["3店で新ルールを試行", "週次で効果を測り修正"],
         ["エリア単位で順次導入", "店長・担当者向け研修"],
         ["KPIを月次でモニタリング", "本部の支援窓口を常設"]],
        ["在庫実態レポート", "課題マップ・改善仮説", "新発注ルール・マニュアル", "効果検証レポート", "展開計画・研修資料",
         "KPIダッシュボード"],
        ["PMO・商品部", "PMO・商品部", "商品部・システム部", "対象3店舗・エリア長", "店舗運営部", "店舗運営部・PMO"],
    ]
    y = 2.45
    for r, (lb, h) in enumerate(zip(labels, heights)):
        row_header(s, lx, y + 0.06, lw, h - 0.12, lb, fill="base", size=14)   # 行見出し：base の箱に白字。高さは行の中身にそろえる
        for c, (x, w) in enumerate(chev):
            v = cells[r][c]
            content = [(t, 1) for t in v] if isinstance(v, list) else [(v, 1)]
            text(s, x + 0.08, y + 0.1, w - 0.1, h - 0.15, content, size=12, anchor="t")
        if r < len(labels) - 1:
            hline(s, lx, y + h, MR - lx, color="rule")
        y += h
    hline(s, lx, y, MR - lx, color="rule")


# ============================================================ 3-10 ホップ・ステップ・ジャンプ
def _p3_10(deck):
    s = _add(deck, "3-10")
    lw = 1.5
    x0, gap = 2.2, 0.2
    cw = (MR - x0 - gap * 2) / 3
    base = 4.05
    steps = [
        ("STEP 1｜ホップ", "2026年度：PB開発の基盤づくり", 0.95, "equal", "base"),
        ("STEP 2｜ステップ", "2027年度：品揃えの拡大", 1.65, "emph2", "white"),
        ("STEP 3｜ジャンプ", "2028年度：独自ブランドの確立", 2.35, "base", "white"),
    ]
    kpi = ["PB売上比率 **12%**（現状 8%）", "PB売上比率 **18%**", "PB売上比率 **25%**"]
    acts = [
        ["PB開発チームを新設（5名）", "売れ筋上位50品目をPB化", "品質基準と製造委託先を再選定"],
        ["PBを300品目へ拡大", "惣菜・日配品のPBを強化", "アプリでPB限定クーポンを配信"],
        ["PBを独立ブランドとして訴求", "近隣の同業へPBを外販", "PB専用の物流網を構築"],
    ]
    # 左：到達度の軸
    line(s, 1.95, base, 1.95, 1.72, color="note", w=1.25, arrow="end")
    text(s, 0.5, 1.7, 1.35, 0.8, ["変革の", "到達度"], size=14, color="note", bold=True, align="r")
    hline(s, 1.95, base, MR - 1.95, color="note", wt=1.0)
    for i, (hd, sub, h, f, c) in enumerate(steps):
        x = x0 + i * (cw + gap)
        box(s, x, base - h, cw, h, [(hd, 0, {"bold": True}), (sub, 0)], fill=f, color=c, size=14, align="l",
            anchor="t", inset=0.15)
    # 下段：行見出し × 3列
    rows = [("目標（KPI）", 0.6, kpi), ("主な施策", 1.45, acts)]
    y = base + 0.18
    for r, (lb, h, vals) in enumerate(rows):
        row_header(s, 0.5, y + 0.05, lw, h - 0.1, lb, size=14)
        for i, v in enumerate(vals):
            x = x0 + i * (cw + gap)
            content = [(t, 1) for t in v] if isinstance(v, list) else [(v, 0)]
            text(s, x + 0.1, y + 0.05, cw - 0.15, h - 0.1, content, size=14, anchor="m" if r == 0 else "t")
        if r == 0:
            hline(s, x0, y + h + 0.02, MR - x0, color="rule")
        y += h + 0.04


# ============================================================ 3-11 ピラミッド
def _p3_11(deck):
    s = _add(deck, "3-11")
    px, pw = 0.5, 4.8
    cx = px + pw / 2
    ytop, ybot = 2.15, 6.25
    H = ybot - ytop

    def half(y):
        return pw / 2 * (y - ytop) / H

    tiers = [
        ("ロイヤル", "base", "white",
         ["月8回以上来店・年30万円以上", "会員5%（4万人）で売上35%"],
         ["専用レジ・優先予約などの特典を拡充", "離反の兆しを検知し店長が声かけ"]),
        ("優良", "emph2", "white",
         ["月4〜7回来店", "会員15%（13万人）で売上30%"],
         ["購入カテゴリを広げてロイヤル化", "生鮮と惣菜の組み合わせ提案"]),
        ("一般", "equal", "base",
         ["月1〜3回来店", "会員45%（38万人）で売上28%"],
         ["アプリ利用を促し来店頻度を上げる", "週末のまとめ買い需要を取り込む"]),
        ("休眠・新規", "bg_hi", "base",
         ["直近3か月の来店が1回以下", "会員35%（30万人）で売上7%"],
         ["費用をかけず自動配信で再来店を促す", "入会後30日の初回体験を設計"]),
    ]
    c1x, c1w = 5.75, 3.2
    c2x = 9.15
    c2w = MR - c2x
    col_header(s, px, 1.6, pw, "顧客ロイヤルティの階層", size=14)
    col_header(s, c1x, 1.6, c1w, "定義・規模", size=14)
    col_header(s, c2x, 1.6, c2w, "打ち手の方向性", size=14)
    n = len(tiers)
    th = H / n
    g = 0.05
    for i, (nm, f, c, d1, d2) in enumerate(tiers):
        ya, yb = ytop + i * th + (g if i else 0), ytop + (i + 1) * th
        if i == 1:
            box(s, c1x - 0.1, ya - g + 0.02, MR - c1x + 0.1, yb - ya + g - 0.02, "", fill="bg_hi")
        if i == 0:
            pts = [(cx, ya), (cx + half(yb), yb), (cx - half(yb), yb)]
            shp = _poly(s, pts, fill=f, content=nm, color=c, size=14, anchor="b")
            _margins(shp, b=0.14)
        else:
            pts = [(cx - half(ya), ya), (cx + half(ya), ya), (cx + half(yb), yb), (cx - half(yb), yb)]
            _poly(s, pts, fill=f, content=nm, color=c, size=14)
        text(s, c1x, ya, c1w, yb - ya, [(t, 1) for t in d1], size=14, anchor="m")
        text(s, c2x, ya, c2w, yb - ya, [(t, 1) for t in d2], size=14, anchor="m")
        if i < n - 1:
            ly = yb + g / 2
            hline(s, cx + half(ly) + 0.15, ly, MR - (cx + half(ly) + 0.15), color="rule")


# ============================================================ 3-12 同心円
def _p3_12(deck):
    s = _add(deck, "3-12")
    ex = 2.2
    cy = 2.62
    R = 0.1464  # 楕円の内接矩形の左右の余白比率
    rings = [  # (右端, 高さ, 色, 文字色, ラベル)
        (MR, 1.95, "equal", "base", ["潜在市場", "商圏320万世帯"]),
        (9.55, 1.55, "emph2", "white", ["既存会員", "85万人"]),
        (6.2, 1.1, "base", "white", ["コア顧客", "12万人"]),
    ]
    col_left = [ex + R * (6.2 - ex), 6.2 + 0.2, 9.55 + 0.2]
    col_right = [6.2 - 0.15, 9.55 - 0.15, MR]
    for k, (xr, h, f, c, lb) in enumerate(rings):
        w = xr - ex
        shp = box(s, ex, cy - h / 2, w, h, [(lb[0], 0, {"bold": True}), (lb[1], 0)], fill=f, color=c, size=14,
                  shape="oval", align="l", inset=0)
        cl = col_left[2 - k]
        _margins(shp, l=max(cl - (ex + R * w), 0), r=0)
    text(s, ML, 1.95, 1.55, 1.3, ["内側ほど", "来店頻度と", "収益性が高い"], size=12, color="note")
    rows = [
        ("定義", [["アプリ会員のうち月4回以上来店"], ["ポイントカード会員（アプリ会員を含む）"], ["当社120店の商圏内の全世帯"]]),
        ("規模・現状", [["会員の14%で売上の52%", "アプリ利用率は70%"], ["会員の購買が売上の78%", "うち半数は月1回以下の来店"],
                    ["当社の世帯シェアは27%", "若年世帯がドラッグ店へ流出"]]),
        ("打ち手", [["個別配信で来店を月1回増やす"], ["特典付与でアプリへ移行"], ["ネットスーパーで新規獲得"]]),
        ("着手時期", [["① 2026年度（最優先）"], ["② 2027年度〜"], ["③ 2028年度〜"]]),
    ]
    y = 3.85
    hts = [0.5, 0.75, 0.5, 0.5]
    hline(s, ML, y - 0.06, CW, color="base", wt=1.0)
    for r, ((lb, vals), h) in enumerate(zip(rows, hts)):
        row_header(s, ML, y + 0.04, 1.9, h - 0.08, lb, size=14)
        for k, v in enumerate(vals):
            x = col_left[k]
            w = col_right[k] - x
            content = [(t, 1) for t in v]
            text(s, x, y, w, h, content, size=12, anchor="m", bold=(r == 3 and k == 0),
                 color="base" if r == 3 else "text")
        y += h
        if r < len(rows) - 1:
            hline(s, ML + 2.05, y + 0.02, CW - 2.05, color="rule")
        y += 0.05


# ============================================================ 3-13 競合ベンチマーク表
def _p3_13(deck):
    s = _add(deck, "3-13", footnote="注：評価は5段階（満ちた円ほど優位）。価格は主要100品の平均売価、品質は顧客調査（n=1,200）による")
    comps = [("当社", "食品スーパー"), ("A社", "総合スーパー"), ("B社", "ディスカウント"), ("C社", "ドラッグストア"),
             ("D社", "ネットスーパー")]
    axes = [
        ("価格", "主要100品の平均売価", [2, 2, 4, 3, 1], "B社より約5%高い。価格競争は避け、PBで値ごろ感を補う"),
        ("品質（生鮮）", "鮮度・味の顧客評価", [4, 3, 1, 0, 2], "唯一の明確な強み。産地直送を訴求の軸に据える"),
        ("品揃え", "取扱品目数・惣菜", [3, 4, 2, 1, 3], "A社に次ぐ水準。惣菜の拡充で差を詰める"),
        ("チャネル", "アプリ・EC・宅配", [1, 3, 0, 2, 4], "最大の弱点。アプリとネットスーパーの強化が急務"),
        ("ブランド・接客", "地域での認知・推奨", [3, 3, 1, 2, 2], "認知は高い。接客品質を全店で標準化する"),
    ]
    ax_w = 2.45
    x0 = ML + ax_w
    cw = 1.25
    ix = x0 + cw * len(comps) + 0.25
    iw = MR - ix
    hy, hh = 1.6, 0.62
    yt = hy + hh
    y_end = 6.25
    rh = (y_end - yt - 0.04) / (len(axes) + 1)
    weak = {0, 3}   # メッセージが指す弱み（価格・チャネル）の行を淡く塗る
    for a in weak:
        box(s, ML, yt + 0.04 + a * rh, CW, rh, "", fill="bg_hi")
    # 当社列の強調（枠）
    highlight(s, x0, hy, cw, y_end - hy, color="emph")
    # 見出し
    text(s, ML, hy, ax_w, hh, "評価軸", size=14, bold=True, color="base", anchor="b")
    for j, (nm, tp) in enumerate(comps):
        tb = text(s, x0 + j * cw, hy, cw, hh, [(nm, 0, {"bold": True, "color": "emph" if j == 0 else "base"}), (tp, 0)],
                  size=12, align="c", anchor="b")
        _first_para_size(tb, 14)
    text(s, ix, hy, iw, hh, "当社への示唆", size=14, bold=True, color="base", anchor="b")
    hline(s, ML, yt + 0.02, CW, color="base", wt=1.0)
    y = yt + 0.04
    totals = [0] * len(comps)
    for a, (nm, crit, lv, imp) in enumerate(axes):
        text(s, ML, y, ax_w - 0.1, rh, [(nm, 0, {"bold": True}), (crit, 0, {"color": "note"})], size=12,
             anchor="m")
        _first_para_size(s.shapes[-1], 14)
        for j, l in enumerate(lv):
            moon(s, x0 + j * cw + cw / 2, y + rh / 2, l, d=0.32)
            totals[j] += l
        text(s, ix, y, iw, rh, imp, size=12, anchor="m", bold=a in weak)
        y += rh
        hline(s, ML, y, CW, color="rule", wt=0.5)
    # 総合評価
    rank = sorted(range(len(totals)), key=lambda k: -totals[k])
    text(s, ML, y, ax_w, rh, [("総合評価", 0, {"bold": True}), ("20点満点・順位", 0, {"color": "note"})], size=12,
         anchor="m")
    _first_para_size(s.shapes[-1], 14)
    for j, t in enumerate(totals):
        text(s, x0 + j * cw, y, cw, rh, [(f"{t}点", 0, {"bold": True}), (f"{rank.index(j) + 1}位", 0)], size=12,
             align="c", anchor="m", color="emph" if j == 0 else "base")
        _first_para_size(s.shapes[-1], 14)
    text(s, ix, y, iw, rh, "総合2位。チャネルを強化すればA社に並べる", size=12, bold=True, color="base", anchor="m")
    hline(s, ML, y_end, CW, color="base", wt=1.0)
    lgw = 3.6
    box(s, MR - lgw, 1.62, 0.3, 0.18, "", fill="bg_hi")
    text(s, MR - lgw + 0.38, 1.56, lgw - 0.38, 0.3, "当社が劣り、優先して手を打つ評価軸", size=12, color="note", anchor="m")


# ============================================================ 6-1 体制図
def _p6_1(deck):
    s = _add(deck, "6-1")
    lx, lw = ML, 1.3
    mx0, mx1 = 2.0, 10.3
    mcx = (mx0 + mx1) / 2
    ex0 = 10.6
    # ステアリングコミッティ
    sy, sh, sw = 1.62, 0.75, 5.0
    b = box(s, mcx - sw / 2, sy, sw, sh, [("DX推進委員会（月1回）", 0, {"bold": True}),
                                         ("委員長：田中 一郎（代表取締役社長）ほか取締役4名", 0)], fill="base", color="white",
            size=12, inset=0.12)
    _first_para_size(b, 14)
    # PMO
    py, ph, pw = 2.67, 0.72, 4.0
    b = box(s, mcx - pw / 2, py, pw, ph, [("事務局（経営企画部 DX推進室・週1回）", 0, {"bold": True}),
                                         ("室長：鈴木 次郎（経営企画部長 兼務）ほか3名", 0)], fill="base", color="white", size=12,
            inset=0.12)
    _first_para_size(b, 14)
    line(s, mcx, sy + sh, mcx, py, color="note", w=1.0)
    # 分科会（WG）
    wgs = [
        ("WG1", "営業改革", "佐藤 花子", "営業本部 営業企画部長", ["営業企画部 3名", "支店の営業課長 4名", "情報システム部 1名"]),
        ("WG2", "生産・物流", "高橋 健太", "生産本部 生産管理部長", ["生産管理部 3名", "工場の生産課 2名", "物流部 2名"]),
        ("WG3", "間接業務の標準化", "伊藤 誠", "管理本部 総務部長", ["経理部 2名", "人事部 2名", "総務部 1名"]),
        ("WG4", "基幹システム刷新", "渡辺 恵", "情報システム部長", ["情報システム部 4名", "各本部のキーユーザー 3名", "内部監査室（陪席）"]),
    ]
    g = 0.2
    n = len(wgs)
    ww = (mx1 - mx0 - g * (n - 1)) / n
    bus, wy = 3.6, 3.78
    hh, lh = 0.62, 0.66
    my = wy + hh + lh
    line(s, mcx, py + ph, mcx, bus, color="note", w=1.0)
    line(s, mx0 + ww / 2, bus, mx0 + (n - 1) * (ww + g) + ww / 2, bus, color="note", w=1.0)
    for i, (no, nm, ld, ttl, mem) in enumerate(wgs):
        x = mx0 + i * (ww + g)
        line(s, x + ww / 2, bus, x + ww / 2, wy, color="note", w=1.0)
        box(s, x, wy, ww, 6.25 - wy, "", fill=None, line="rule", line_w=0.75)
        box(s, x, wy, ww, hh, [(no, 0), (nm, 0)], fill="equal", color="base", size=14, bold=True)
        tb = text(s, x + 0.12, wy + hh, ww - 0.2, lh, [(ld, 0, {"bold": True, "color": "base"}), (ttl, 0, {"color": "note"})],
                  size=12, anchor="m")
        _first_para_size(tb, 14)
        hline(s, x + 0.12, my, ww - 0.24, color="rule")
        text(s, x + 0.12, my + 0.12, ww - 0.2, 6.25 - my - 0.17, [(m, 1) for m in mem], size=12, space=3)
    # 左の階層ラベル
    for (y, h, t) in [(sy, sh, "意思決定"), (py, ph, "推進・統括"), (wy, hh, "分科会（WG）"), (wy + hh, lh, "リーダー")]:
        text(s, lx, y, lw, h, t, size=12, bold=True, color="note", anchor="m")
    text(s, lx, my + 0.12, lw, 0.3, "メンバー", size=12, bold=True, color="note")
    # 外部支援（点線で社内と区別）
    b = box(s, ex0, py, MR - ex0, 6.25 - py,
            [("外部支援", 0, {"bold": True, "color": "base"}),
             ("システム会社 5名", 1), ("基幹システムの構築・移行", 2),
             ("コンサルタント 2名", 1), ("事務局の運営支援", 2), ("各WGの論点整理", 2)],
            fill="white", color="text", size=12, align="l", anchor="t", line="other", line_w=1.0, dash=True, inset=0.15,
            space=4)
    _first_para_size(b, 14)
    _margins(b, t=0.12)
    line(s, ex0, py + ph / 2, mcx + pw / 2, py + ph / 2, color="other", w=1.0, dash=True, arrow="end")


# ============================================================ 6-2 プロフィール
def _p6_2(deck):
    s = _add(deck, "6-2", source="出所：架空の人物・経歴（型の説明用）")
    people = [
        ("鈴木 次郎", "経営企画部長 兼 DX推進室長", "事務局の統括と、推進委員会の運営（兼務）",
         ["1996年入社。経理→経営企画部", "中期経営計画の策定を主導", "全社PJの事務局を3回担当"], "全社計画・予算管理"),
        ("佐藤 花子", "営業本部 営業企画部長", "WG1（営業改革）のリーダー（兼務）",
         ["2001年入社。法人営業を12年", "販売管理システムの導入を主導", "2拠点で支店長を歴任"], "法人営業・販売管理"),
        ("高橋 健太", "生産本部 生産管理部長", "WG2（生産・物流）のリーダー（兼務）",
         ["2003年入社。工場で生産計画", "需給調整会議の立ち上げに参画", "QC検定1級を保有"], "生産計画・品質管理"),
        ("渡辺 恵", "情報システム部長", "WG4（基幹システム刷新）のリーダー（専任）",
         ["2004年入社。基幹システムを担当", "会計システム更改でPMを担当", "ITストラテジスト資格を保有"], "システム企画・IT統制"),
    ]
    n = len(people)
    g = 0.3
    cw = (CW - g * (n - 1)) / n
    d = 1.2
    for i, (nm, role, resp, career, skill) in enumerate(people):
        x = ML + i * (cw + g)
        cx = x + cw / 2
        box(s, cx - d / 2, 1.62, d, d, "写真", fill="bg_soft", color="note", size=12, shape="oval", line="rule",
            line_w=1.0)
        text(s, x, 2.9, cw, 0.32, nm, size=14, bold=True, color="base", align="c", anchor="m")
        text(s, x, 3.22, cw, 0.28, role, size=12, color="note", align="c", anchor="m")
        hline(s, x, 3.6, cw, color="base", wt=1.0)
        text(s, x, 3.7, cw, 0.72, [("役割", 0, {"bold": True, "color": "base"}), (resp, 0)], size=12)
        text(s, x, 4.5, cw, 1.25, [("経歴", 0, {"bold": True, "color": "base"})] + [(c, 1) for c in career], size=12,
             space=6)
        hline(s, x, 5.82, cw, color="rule")
        tb = text(s, x, 5.88, cw, 0.37, [("専門：", 0, {"bold": True, "color": "base"})], size=12, anchor="m")
        r = tb.text_frame.paragraphs[0].add_run()
        r.text = skill
        r.font.size = Pt(12)
        r.font.color.rgb = rgb("text")
