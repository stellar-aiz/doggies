"""カテゴリ5「プロセス・フロー」の型（5-2〜5-10）
例のケース：中堅BtoB製造業「当社」の業務改革（S&OP・在庫削減・受発注刷新）"""
import sys; sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..'))
import math
from slide_kit import *
from slide_kit import _no_shadow

CAT = "プロセス・フロー"
SRC = "出所：架空のデータ（型の説明用）"
SRC_Q = "出所：架空の事例（型の説明用）"
L09 = "message_only"

PATTERNS = [
    {"id": "5-2", "name": "プロセス図（スイムレーン）", "category": CAT,
     "layout": L09, },
    {"id": "5-3", "name": "プロセス図2：課題とアクション", "category": CAT,
     "layout": L09, },
    {"id": "5-4", "name": "ぐるぐる（ステップ）かたつむり", "category": CAT,
     "layout": L09, },
    {"id": "5-5", "name": "カスタマージャーニーとエモーションカーブ", "category": CAT,
     "layout": L09, },
    {"id": "5-6", "name": "フローチャート", "category": CAT,
     "layout": L09, },
    {"id": "5-7", "name": "矢羽ワークプラン", "category": CAT,
     "layout": L09, },
    {"id": "5-8", "name": "ガントチャート", "category": CAT,
     "layout": L09, },
    {"id": "5-9", "name": "ファネル", "category": CAT,
     "layout": L09, },
    {"id": "5-10", "name": "これまでの取組と今後の活用", "category": CAT,
     "layout": L09, },
]

MSG = {
    "5-2": "新商品の開発を企画・開発・発売のゲート審査でつなぎ、企画から発売までを12か月から9か月に縮める",
    "5-3": "在庫過多を招く課題を施策に束ね、今期は12課題のうち10課題に着手して在庫回転日数を20日縮める",
    "5-4": "診断・構想・合意を9月までに終え、10月からは実行・計測・改善のサイクルを毎月まわす",
    "5-5": "顧客の不満は見積と納期の回答待ちに集中しており、回答を即日化すれば受注率を10pt高められる",
    "5-6": "受注から出荷までの判断は2か所で、在庫充足の判断を即日化すれば納期回答を3日から当日にできる",
    "5-7": "S&OP構築と需要予測の高度化を重点に、12か月で全社展開まで進め在庫回転日数を20日短縮する",
    "5-8": "構想策定は予定どおり完了し、実行フェーズでは受発注システム開発と業務設計の同期が成否を分ける",
    "5-9": "受注率低迷の主因は、業界水準60%に対して40%にとどまる商談から提案への移行率にあり、提案の型づくりが最優先だ",
    "5-10": "過去2年の診断と対応策の蓄積は、次期中計と他事業部への横展開の土台としてそのまま活かせる",
}


# ============================================================ helpers（このモジュール専用）
def _notes(pid, extra=None):
    """ノートは 05b_pattern_details.md から作る（解説の正本は05b。ここに文章を書かない）"""
    return pattern_notes(pid, MSG[pid])


def _new(deck, pid, source=SRC, footnote=None):
    p = next(x for x in PATTERNS if x["id"] == pid)
    return deck.add(p["layout"], tracker=f"型 {pid}｜{CAT}｜{p['name']}", message=MSG[pid],
                    source=source, footnote=footnote, notes=_notes(pid))


def _adj(shp, **vals):
    """プリセット図形の調整値を OOXML の生値で設定（角度は 60000=1度）"""
    av = shp._element.spPr.find(qn("a:prstGeom")).find(qn("a:avLst"))
    for e in list(av):
        av.remove(e)
    for k, v in vals.items():
        av.append(av.makeelement(qn("a:gd"), {"name": k, "fmla": f"val {int(v)}"}))
    return shp


def _sizes(shp, sizes):
    """段落ごとに文字サイズを指定（1つの図形に見出し14＋本文12を入れるとき）"""
    for p, sz in zip(shp.text_frame.paragraphs, sizes):
        for r in p.runs:
            r.font.size = Pt(sz)
    return shp


def _margins(shp, l=None, r=None, t=None, b=None):
    tf = shp.text_frame
    if l is not None: tf.margin_left = Inches(l)
    if r is not None: tf.margin_right = Inches(r)
    if t is not None: tf.margin_top = Inches(t)
    if b is not None: tf.margin_bottom = Inches(b)
    return shp


def _num(s, cx, cy, n, d=0.3, fill="base", color="white", size=12):
    """番号の丸（2桁でも折り返さない）"""
    b = num_circle(s, cx, cy, n, d=d, fill=fill, color=color, size=size)
    b.text_frame.word_wrap = False
    return b


def _chev(s, x, y, w, h, label, fill="base", color="white", size=14, first=False, depth=0.16, bold=True,
          inset=0.14):
    """矢羽1本（first=True で左端が平らな五角形）。depth=先端の深さ(in)"""
    b = box(s, x, y, w, h, label, fill=fill, color=color, size=size, bold=bold,
            shape="pentagon" if first else "chevron", inset=inset)
    _adj(b, adj=depth / min(w, h) * 100000)
    if not first:
        _margins(b, l=inset + depth * 0.6)
    return b


def _arr(s, x1, y1, x2, y2, color="note", w=1.0):
    return line(s, x1, y1, x2, y2, color=color, w=w, arrow="end")


def _path(s, pts, color="note", w=1.0, arrow=True):
    """折れ線（カギ線）。最後の区間にだけ矢じり"""
    for i in range(len(pts) - 1):
        last = i == len(pts) - 2
        line(s, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], color=color, w=w,
             arrow="end" if (last and arrow) else None)


def _tri(s, cx, cy, w, h, rot, fill="base"):
    """二等辺三角形（矢じり・マイルストーン）。rot=0 で上向き、時計回りに回転"""
    t = box(s, cx - w / 2, cy - h / 2, w, h, "", fill=fill, shape="triangle")
    t.rotation = rot % 360
    return t


def _poly(s, pts, fill="base", line_c=None, content="", color="white", size=14, bold=True, close=True, lw=0.75):
    """フリーフォームの多角形・折れ線（図形自身に文字を持てる）"""
    E = 914400
    fb = s.shapes.build_freeform(int(pts[0][0] * E), int(pts[0][1] * E), scale=1.0)
    fb.add_line_segments([(int(px * E), int(py * E)) for px, py in pts[1:]], close=close)
    shp = fb.convert_to_shape()
    if fill:
        shp.fill.solid(); shp.fill.fore_color.rgb = rgb(fill)
    else:
        shp.fill.background()
    if line_c:
        shp.line.color.rgb = rgb(line_c); shp.line.width = Pt(lw)
    else:
        shp.line.fill.background()
    _no_shadow(shp)
    tf = shp.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.04)
    tf.margin_top = tf.margin_bottom = Inches(0.02)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    if content:
        write(tf, content, size=size, bold=bold, color=color, align="c")
    return shp


def _curve(s, pts, color="base", w=2.25, steps=16):
    """点列を Catmull-Rom で補間した滑らかな曲線（フリーフォームの開いた線）"""
    P = [pts[0]] + list(pts) + [pts[-1]]
    out = []
    for i in range(1, len(P) - 2):
        p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
        for k in range(steps):
            t = k / steps
            t2, t3 = t * t, t * t * t
            out.append(tuple(0.5 * ((2 * p1[j]) + (-p0[j] + p2[j]) * t + (2 * p0[j] - 5 * p1[j] + 4 * p2[j] - p3[j]) * t2
                                    + (-p0[j] + 3 * p1[j] - 3 * p2[j] + p3[j]) * t3) for j in range(2)))
    out.append(pts[-1])
    c = _poly(s, out, fill=None, line_c=color, close=False, lw=w)
    return c


def _legend_row(s, x, y, items, widths, size=12, sw=0.16):
    """横並びの凡例。items=[(ラベル, 色 or 描画関数)]、widths=各項目の幅"""
    xx = x
    for (label, col), wd in zip(items, widths):
        if callable(col):
            mw = col(s, xx, y)
        else:
            box(s, xx, y + 0.04, sw, sw, "", fill=col, line="other" if col == "white" else None)
            mw = sw
        text(s, xx + mw + 0.08, y, wd - mw - 0.08, 0.24, label, size=size, color="text", anchor="m")
        xx += wd


# ============================================================ build
def build(deck):
    _p5_2(deck)
    _p5_3(deck)
    _p5_4(deck)
    _p5_5(deck)
    _p5_6(deck)
    _p5_7(deck)
    _p5_8(deck)
    _p5_9(deck)
    _p5_10(deck)


# ------------------------------------------------------------ 5-2 スイムレーン
def _p5_2(deck):
    s = _new(deck, "5-2", source=SRC_Q)
    # 凡例
    def lg_new(s, x, y):
        box(s, x, y + 0.03, 0.3, 0.18, "", fill=None, line="emph", line_w=1.25, dash=True); return 0.3
    def lg_old(s, x, y):
        box(s, x, y + 0.03, 0.3, 0.18, "", fill="bg_hi"); return 0.3
    def lg_mtg(s, x, y):
        box(s, x, y + 0.03, 0.3, 0.18, "", fill="base"); return 0.3
    def lg_task(s, x, y):
        box(s, x, y + 0.03, 0.3, 0.18, "", fill="white", line="base"); return 0.3
    def lg_arr(s, x, y):
        _arr(s, x, y + 0.12, x + 0.3, y + 0.12); return 0.3
    _legend_row(s, 0.5, 1.6, [("新たに設けるプロセス", lg_new), ("既存プロセスを改善", lg_old),
                              ("ゲート審査（会議体）", lg_mtg), ("業務タスク", lg_task), ("情報の流れ", lg_arr)],
                [2.45, 2.25, 2.2, 1.6, 1.6])
    # 段階の矢羽（開発の段階）
    X0 = 2.1
    stages = [(X0, 5.75, "1〜2か月目　企画"), (5.75, 8.55, "3〜6か月目　開発"),
              (8.55, 12.83, "7〜9か月目　発売準備")]
    for i, (a, b, lb) in enumerate(stages):
        _chev(s, a + (0.04 if i else 0), 1.98, b - a - (0.04 if i else 0) + (0.14 if i < 2 else 0), 0.38, lb,
              first=(i == 0), depth=0.14)
    text(s, 0.5, 1.98, 1.45, 0.38, "部門", size=14, bold=True, color="base", anchor="m")
    # レーン
    lanes = ["経営会議", "商品企画部", "研究開発部", "品質保証部", "工場", "営業本部"]
    TOP, BOT = 2.48, 6.28
    LH = (BOT - TOP) / len(lanes)
    yc = [TOP + LH * i + LH / 2 for i in range(len(lanes))]
    # 背景：既存プロセス（淡色）＝開発段階の各部門の作業
    box(s, 5.8, TOP + LH * 2 + 0.03, 1.72, LH * 3 - 0.06, "", fill="bg_hi")
    for i, nm in enumerate(lanes):
        row_header(s, 0.5, TOP + LH * i + 0.04, 1.45, LH - 0.08, nm)
        if i < len(lanes) - 1:
            hline(s, X0, TOP + LH * (i + 1), 12.83 - X0, color="rule", dash=True)
    # 新たなプロセス（点線枠）＝企画段階の審査と、発売判定
    highlight(s, 2.14, TOP + 0.03, 3.56, LH * 2 - 0.06, color="emph", dash=True)
    highlight(s, 10.08, TOP + 0.03, 2.72, LH * 6 - 0.06, color="emph", dash=True)
    TW, TH = 1.15, 0.48

    def task(x, lane, label):
        box(s, x, yc[lane] - TH / 2, TW, TH, label, fill="white", color="text", line="base", size=12, inset=0.04)
        return x, x + TW

    def meeting(x, l0, l1, label, w=0.62):
        y = TOP + LH * l0 + 0.08
        box(s, x, y, w, LH * (l1 - l0 + 1) - 0.16, label, fill="base", color="white", size=14, bold=True, inset=0.04)
        return x, x + w

    # 企画：顧客の声 → コンセプト → 事業性 → 企画審査
    task(2.28, 5, ["顧客の要望", "を集約"])
    task(2.28, 1, ["コンセプト", "を作成"])
    task(3.62, 1, ["事業性", "を試算"])
    _arr(s, 2.28 + TW / 2, yc[5] - TH / 2, 2.28 + TW / 2, yc[1] + TH / 2)
    _arr(s, 2.28 + TW, yc[1], 3.62, yc[1])
    g1 = meeting(4.96, 0, 1, "企画審査")
    _arr(s, 3.62 + TW, yc[1], g1[0], yc[1])
    # 開発：研究開発・品質保証・工場が並行 → 開発審査
    bus = 5.7
    _path(s, [(g1[1], yc[1]), (bus, yc[1]), (bus, yc[4])], arrow=False)
    task(5.92, 2, ["試作品", "を開発"])
    task(5.92, 3, ["品質基準", "を設定"])
    task(5.92, 4, ["量産条件", "を確認"])
    for ln in (2, 3, 4):
        _arr(s, bus, yc[ln], 5.92, yc[ln])
    g2 = meeting(7.62, 0, 5, "開発審査")
    for ln in (2, 3, 4):
        _arr(s, 5.92 + TW, yc[ln], g2[0], yc[ln])
    # 発売準備：量産・品質・販促 → 発売判定 → 発売
    task(8.78, 3, ["初期流動", "を管理"])
    task(8.78, 4, ["量産", "を開始"])
    task(8.78, 5, ["販促計画", "を策定"])
    for ln in (3, 4, 5):
        _arr(s, g2[1], yc[ln], 8.78, yc[ln])
    g3 = meeting(10.18, 0, 5, "発売判定")
    for ln in (3, 4, 5):
        _arr(s, 8.78 + TW, yc[ln], g3[0], yc[ln])
    OX = 11.5
    task(OX, 1, ["発売3か月後", "に効果検証"])
    task(OX, 4, ["生産量", "を調整"])
    task(OX, 5, ["全国の販路", "へ出荷"])
    for ln in (1, 4, 5):
        _arr(s, g3[1], yc[ln], OX, yc[ln])


# ------------------------------------------------------------ 5-3 課題とアクション
def _p5_3(deck):
    s = _new(deck, "5-3", source=SRC_Q)
    KIND = {"A": ("base", "white"), "B": ("emph2", "white"), "C": ("equal", "base")}
    _legend_row(s, 2.5, 1.6, [("施策A：月次S&OPの導入", "base"), ("施策B：需要予測・計画の高度化", "emph2"),
                              ("施策C：在庫KPIと評価の見直し", "equal"),
                              ("次年度に検討", lambda s, x, y: (box(s, x, y + 0.04, 0.16, 0.16, "", fill="white",
                                                                   line="other", dash=True), 0.16)[1])],
                [2.45, 2.95, 2.9, 1.6])
    cols = ["製品企画", "需要予測", "生産計画", "部材調達", "製造", "出荷・営業"]
    X0 = 2.5
    CWID = (12.83 - X0) / len(cols)
    for i, c in enumerate(cols):
        _chev(s, X0 + i * CWID + (0.03 if i else 0), 1.98, CWID - (0.03 if i else 0) + (0.12 if i < 5 else 0), 0.38,
              c, first=(i == 0), depth=0.12)
    TOP, BOT = 2.46, 6.3
    rows = ["定番品", "新製品", "廃番予定品", "保守部品", "システム基盤", "業績管理・KPI"]
    RH = (BOT - TOP) / len(rows)
    # 行見出し（製販プロセスは3行をまとめる）
    box(s, 0.5, TOP + 0.03, 0.62, RH * 3 - 0.06, "製販", fill="base", color="white", size=14, bold=True, inset=0.04)
    for r, nm in enumerate(rows):
        if r < 3:
            row_header(s, 1.16, TOP + RH * r + 0.03, 1.24, RH - 0.06, nm, size=12)
        else:
            row_header(s, 0.5, TOP + RH * r + 0.03, 1.9, RH - 0.06, nm)
        for c in range(len(cols)):
            box(s, X0 + c * CWID + 0.03, TOP + RH * r + 0.03, CWID - 0.06, RH - 0.06, "", fill="bg_soft")

    def issue(n, c0, c1, r0, r1, label, kind):
        x = X0 + c0 * CWID + 0.03
        y = TOP + r0 * RH + 0.03
        w = (c1 - c0 + 1) * CWID - 0.06
        h = (r1 - r0 + 1) * RH - 0.06
        if kind == "N":
            b = box(s, x, y, w, h, label, fill="white", color="note", line="other", dash=True, size=12, align="l",
                    inset=0.08)
            nc, tc = "other", "white"
        else:
            f, fc = KIND[kind]
            b = box(s, x, y, w, h, label, fill=f, color=fc, size=12, align="l", inset=0.08)
            nc, tc = ("white", "base")
        _margins(b, l=0.44)
        if r1 > r0:
            b.text_frame.vertical_anchor = MSO_ANCHOR.TOP
            _margins(b, t=0.16)
        _num(s, x + 0.22, y + min(h / 2, 0.29), n, fill=nc, color=tc)

    issue(1, 0, 0, 0, 1, "品番追加の基準がなく派生品が増え続ける", "C")
    issue(2, 0, 0, 2, 2, "廃番時期の共有が遅い", "A")
    issue(3, 1, 2, 0, 0, "営業見込みと生産計画を別々に作成している", "A")
    issue(4, 1, 1, 1, 1, "切替時の予測手法がない", "B")
    issue(5, 2, 2, 1, 1, "旧製品の停止判断が遅い", "N")
    issue(6, 3, 3, 0, 2, "部材を大ロットで先行手配し、切替時に余剰が出る", "B")
    issue(7, 5, 5, 0, 2, "期末の押込み販売で拠点在庫が偏る", "C")
    issue(8, 0, 2, 3, 3, "保守部品の所要量を経験則で決めている", "B")
    issue(9, 5, 5, 3, 3, "拠点間で在庫が重複", "N")
    issue(10, 2, 4, 4, 4, "拠点別の在庫がリアルタイムに見えない", "A")
    issue(11, 0, 4, 5, 5, "在庫の責任部門が曖昧で、在庫回転日数が部門KPIに入っていない", "C")
    issue(12, 5, 5, 4, 5, "営業評価が売上のみで在庫を問わない", "C")


# ------------------------------------------------------------ 5-4 かたつむり
def _p5_4(deck):
    s = _new(deck, "5-4", source=SRC_Q)
    SPLIT = 7.38
    # 期間の括り
    for a, b, lb in ((0.5, SPLIT - 0.08, "改革の実行前：構想と社内合意（2026年4〜9月）"),
                     (SPLIT + 0.08, 12.83, "改革の実行後：運用と継続改善（2026年10月〜）")):
        text(s, a, 1.62, b - a, 0.28, lb, size=14, bold=True, color="base", align="c", anchor="m")
        line(s, a, 2.04, b, 2.04, color="base", w=1.0, arrow="both")
    vline(s, SPLIT, 1.66, 0.5, color="base", wt=1.0)
    # 直線部：矢羽
    Y, T = 2.3, 0.7
    R = 1.95
    CX, CY = 10.2, Y + R
    labels = ["① 現状診断", "② 構想策定", "③ 合意形成"]
    CWD = 2.26
    for i, lb in enumerate(labels):
        _chev(s, 0.5 + i * (CWD + 0.06), Y, CWD + 0.18, T, lb, first=(i == 0), depth=0.22)
    x4 = 0.5 + 3 * (CWD + 0.06)
    # ④ は円弧の頂点（CX）まで延び、先端は円弧に溶け込む
    _chev(s, x4, Y, CX + 0.3 - x4, T, "④ 施策の実行", depth=0.22)
    # 円弧（12時→時計回り→8時過ぎ）＋矢じり
    arc = box(s, CX - R, CY - R, 2 * R, 2 * R, "", fill="base", shape="arc")
    _adj(arc, adj1=270 * 60000, adj2=197 * 60000, adj3=T / (2 * R) * 100000)
    th = math.radians(197)
    rm = R - T / 2
    ex, ey = CX + rm * math.cos(th), CY + rm * math.sin(th)
    tx, ty = -math.sin(th), math.cos(th)
    _tri(s, ex + tx * 0.2, ey + ty * 0.2, 1.1, 0.45, math.degrees(math.atan2(ty, tx)) + 90, fill="base")
    # 円弧上の段階
    for ang, lb in ((20, ["⑤ KPIの", "月次モニタリング"]), (90, ["⑥ 要因分析と", "振り返り"]),
                    (160, ["⑦ 改善策の", "立案・標準化"])):
        a_ = math.radians(ang)
        bx, by = CX + rm * math.cos(a_), CY + rm * math.sin(a_)
        box(s, bx - 0.88, by - 0.31, 1.76, 0.62, lb, fill="white", color="base", line="base", line_w=1.0, size=14,
            bold=True, inset=0.04)
    text(s, CX - 0.8, CY - 0.85, 1.6, 0.6, ["毎月まわす", "改善サイクル"], size=14, bold=True, color="base", align="c",
         anchor="m")
    # 直線部の中身
    bodies = [
        ("4〜5月", ["受注・在庫データ3年分を分析", "部門インタビュー40名", "業務フローを可視化"], "課題一覧（12項目）"),
        ("6〜7月", ["あるべきS&OPプロセスを設計", "在庫KPIと目標値を設定", "施策の投資対効果を試算"], "改革構想書"),
        ("8〜9月", ["経営会議で投資を承認", "全拠点で説明会を実施", "推進体制と責任者を決定"], "実行計画・推進体制"),
    ]
    for i, (per, acts, out) in enumerate(bodies):
        x = 0.5 + i * (CWD + 0.06)
        w = CWD - 0.1
        top = col_header(s, x, 3.2, w, per, size=14, color="base")
        text(s, x, top + 0.04, w, 1.5, [(a_, 1) for a_ in acts], size=12, space=6)
        text(s, x, 5.3, w, 0.24, "成果物", size=12, bold=True, color="note")
        box(s, x, 5.56, w, 0.62, out, fill="bg_hi", color="base", size=12, bold=True, inset=0.06)


# ------------------------------------------------------------ 5-5 カスタマージャーニー
def _p5_5(deck):
    s = _new(deck, "5-5", source="出所：顧客インタビュー（架空の事例、n=24）")
    X0, HW = 2.25, 1.65
    phases = ["課題認識", "情報収集", "比較検討", "発注・納品", "利用・保守"]
    CWD = (12.83 - X0) / len(phases)
    focus = 3
    TOP, BOT = 2.1, 6.28
    # フォーカス列のハイライト（背景）
    box(s, X0 + focus * CWD + 0.02, TOP, CWD - 0.04, BOT - TOP, "", fill="bg_hi")
    for i, p in enumerate(phases):
        _chev(s, X0 + i * CWD + (0.03 if i else 0), 1.6, CWD - (0.03 if i else 0) + (0.14 if i < 4 else 0), 0.4, p,
              first=(i == 0), depth=0.14)
    text(s, 0.5, 1.6, HW, 0.4, "フェーズ", size=14, bold=True, color="base", anchor="m")
    # 感情帯
    ET, EB = TOP, 4.1
    row_header(s, 0.5, ET + 0.04, HW, EB - ET - 0.08, "顧客の感情")
    MID = (ET + EB) / 2
    hline(s, X0 + 0.1, MID, 12.83 - X0 - 0.2, color="rule", dash=True)
    text(s, X0 + 0.08, ET + 0.06, 0.6, 0.24, "満足", size=12, color="note")
    text(s, X0 + 0.08, EB - 0.3, 0.6, 0.24, "不満", size=12, color="note")
    vals = [-0.6, 1.0, -1.0, -2.0, 1.6]
    voices = ["「部品切れで生産停止」", "「カタログが見やすい」", "「見積回答が遅すぎる」",
              "「納期回答が遅く不安」", "「保守対応が早く安心」"]
    AMP = 0.28
    pts = [(X0 + CWD * (i + 0.5), MID - v * AMP) for i, v in enumerate(vals)]
    _curve(s, pts, color="base", w=2.25)
    low = vals.index(min(vals))
    for i, ((px, py), v) in enumerate(zip(pts, vals)):
        d = 0.2
        box(s, px - d / 2, py - d / 2, d, d, "", fill="neg" if i == low else "base", shape="oval", line="white",
            line_w=1.0)
        ly = py - 0.42 if v >= 0 else py + 0.14
        text(s, px - CWD / 2 + 0.06, ly, CWD - 0.12, 0.26, voices[i], size=12, color="neg" if i == low else "text",
             bold=(i == low), align="c", anchor="m")
    # 下段
    rows = [
        ("行動", [["設備故障・部品不足が発生", "代替品の要否を検討"], ["Webカタログで仕様を確認", "営業担当に問い合わせ"],
                 ["3社から相見積りを取得", "価格と納期を比較"], ["注文書をFAXで送付", "納期回答を待ち督促"],
                 ["設置・試運転", "保守契約で定期点検"]]),
        ("タッチポイント", [["保全担当の社内報告"], ["Webサイト", "営業担当"], ["見積書", "技術資料"],
                        ["受注センター（電話・FAX）"], ["サービスエンジニア"]]),
        ("ペインポイント", [["原因の特定に時間がかかる"], ["在庫と納期がWebで分からない"], ["見積回答まで平均5営業日"],
                       ["納期回答まで平均3日"], ["大きな不満はない"]]),
    ]
    RT = EB + 0.04
    RHs = [0.78, 0.68, 0.68]
    y = RT
    for r, (nm, cells) in enumerate(rows):
        rh = RHs[r]
        row_header(s, 0.5, y + 0.04, HW, rh - 0.08, nm)
        for c, cell in enumerate(cells):
            bold = r == 2 and c == focus
            text(s, X0 + c * CWD + 0.1, y + 0.04, CWD - 0.18, rh - 0.08, [(t, 1, {"bold": bold}) for t in cell],
                 size=12, anchor="m", color="text")
        y += rh
        if r < len(rows) - 1:
            hline(s, X0, y, 12.83 - X0, color="rule")
    hline(s, X0, EB, 12.83 - X0, color="base", wt=0.75)
    for i in range(1, len(phases)):
        vline(s, X0 + i * CWD, TOP, BOT - TOP, color="rule", dash=True)


# ------------------------------------------------------------ 5-6 フローチャート
def _p5_6(deck):
    s = _new(deck, "5-6", source=SRC_Q)
    CWD = (12.83 - 0.5) / 5
    cx = [0.5 + CWD * (i + 0.5) for i in range(5)]
    heads = ["受注受付", "受注登録・在庫確認", "引当・生産", "出荷準備・品質検査", "出荷・請求"]
    W, H = 1.9, 0.46
    for i, hd in enumerate(heads):
        col_header(s, cx[i] - W / 2 - 0.05, 1.6, W + 0.1, hd, size=14)
    ry = [2.38, 3.24, 4.1, 4.96, 5.92]
    DW, DH = 2.0, 0.76

    def node(c, r, label, kind, focus=False):
        shp = {"term": "flow_terminator", "proc": "rect", "data": "parallelogram", "dec": "diamond"}[kind]
        w, h = (DW, DH) if kind == "dec" else (W, H)
        box(s, cx[c] - w / 2, ry[r] - h / 2, w, h, label, fill="base" if focus else "white",
            color="white" if focus else "text", line="base", line_w=1.0, size=12, bold=focus, shape=shp, inset=0.06)
        return cx[c], ry[r], w, h

    node(0, 0, "開始：注文書を受領", "term")
    node(1, 0, "受注情報を登録", "proc")
    node(1, 1, ["在庫で", "足りるか"], "dec", focus=True)
    node(2, 1, "在庫を引き当てる", "proc")
    node(2, 2, "出荷指示を作成", "proc")
    node(3, 2, "出荷指示書", "data")
    node(1, 3, "生産指示を発行", "proc")
    node(2, 3, "工場で生産", "proc")
    node(3, 3, ["検査に", "合格か"], "dec")
    node(3, 4, "不良品を手直し", "proc")
    node(4, 3, "出荷・納品", "proc")
    node(4, 4, "終了：請求処理へ", "term")
    C = "note"
    _arr(s, cx[0] + W / 2, ry[0], cx[1] - W / 2, ry[0], color=C)
    _arr(s, cx[1], ry[0] + H / 2, cx[1], ry[1] - DH / 2, color=C)
    _arr(s, cx[1] + DW / 2, ry[1], cx[2] - W / 2, ry[1], color=C)
    text(s, cx[1] + DW / 2 + 0.02, ry[1] - 0.3, 0.5, 0.24, "Yes", size=12, color="note")
    _arr(s, cx[1], ry[1] + DH / 2, cx[1], ry[3] - H / 2, color=C)
    text(s, cx[1] + 0.08, ry[1] + DH / 2 + 0.04, 0.5, 0.24, "No", size=12, color="note")
    _arr(s, cx[2], ry[1] + H / 2, cx[2], ry[2] - H / 2, color=C)
    _arr(s, cx[2] + W / 2, ry[2], cx[3] - W / 2 + 0.05, ry[2], color=C)
    _path(s, [(cx[3] + W / 2 - 0.05, ry[2]), (cx[4], ry[2]), (cx[4], ry[3] - H / 2)], color=C)
    _arr(s, cx[1] + W / 2, ry[3], cx[2] - W / 2, ry[3], color=C)
    _arr(s, cx[2] + W / 2, ry[3], cx[3] - DW / 2, ry[3], color=C)
    _arr(s, cx[3] + DW / 2, ry[3], cx[4] - W / 2, ry[3], color=C)
    text(s, cx[3] + DW / 2 + 0.02, ry[3] - 0.3, 0.5, 0.24, "Yes", size=12, color="note")
    _arr(s, cx[3], ry[3] + DH / 2, cx[3], ry[4] - H / 2, color=C)
    text(s, cx[3] + 0.08, ry[3] + DH / 2 + 0.02, 0.5, 0.24, "No", size=12, color="note")
    _path(s, [(cx[3] - W / 2, ry[4]), (cx[2], ry[4]), (cx[2], ry[3] + H / 2)], color=C)
    _arr(s, cx[4], ry[3] + H / 2, cx[4], ry[4] - H / 2, color=C)
    # 凡例
    def mk(shape, fill="white"):
        def f(s, x, y):
            box(s, x, y + 0.03, 0.42, 0.2, "", fill=fill, line="base", line_w=0.75, shape=shape)
            return 0.42
        return f
    def arrow_mk(s, x, y):
        _arr(s, x, y + 0.13, x + 0.42, y + 0.13, color=C); return 0.42
    items = [("開始・終了", mk("flow_terminator")), ("処理", mk("rect")), ("入出力", mk("parallelogram")),
             ("判断", mk("diamond")), ("処理の流れ", arrow_mk), ("本日の論点", mk("rect", "base"))]
    LY = 4.1
    text(s, cx[0] - W / 2, LY, W, 0.26, "凡例", size=12, bold=True, color="note", anchor="m")
    hline(s, cx[0] - W / 2, LY + 0.3, W, color="rule")
    for k, it in enumerate(items):
        _legend_row(s, cx[0] - W / 2, LY + 0.38 + k * 0.28, [it], [W])


# ------------------------------------------------------------ 5-7 矢羽ワークプラン
def _p5_7(deck):
    s = _new(deck, "5-7", source=SRC_Q)
    HX, HW = 0.5, 1.75
    MX = 2.4
    MW = 0.6
    PX = MX + 12 * MW + 0.2
    col_header(s, HX, 1.6, HW, "施策")
    col_header(s, MX, 1.6, 12 * MW, "スケジュール（2026年度）")
    col_header(s, PX, 1.6, 12.83 - PX, "取組方針")
    _legend_row(s, MX + 12 * MW - 3.0, 1.66, [("重点取組領域（本日ご説明）", "bg_hi")], [3.0])
    months = ["4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月", "1月", "2月", "3月"]
    for i, m in enumerate(months):
        text(s, MX + i * MW, 2.02, MW, 0.24, m, size=12, color="note", align="c", anchor="m")
    TOP, BOT = 2.32, 6.3
    rows = ["全体統括・PMO", ["S&OPプロセス", "の構築"], ["需要予測の", "高度化"], ["在庫KPI・", "評価制度"],
            ["在庫の", "可視化基盤"]]
    RH = (BOT - TOP) / len(rows)
    focus = (1, 2)
    for r in focus:
        box(s, MX - 0.05, TOP + RH * r + 0.02, 12.83 - MX + 0.05, RH - 0.04, "", fill="bg_hi")
    for k in range(13):
        vline(s, MX + k * MW, TOP, BOT - TOP, color="rule", wt=0.5, dash=True)
    for r, nm in enumerate(rows):
        row_header(s, HX, TOP + RH * r + 0.05, HW, RH - 0.1, nm)
        if r < len(rows) - 1:
            hline(s, MX, TOP + RH * (r + 1), 12.83 - MX, color="rule")

    def bar(r, m0, m1, label, lane=None, fill="base", color="white"):
        y = TOP + RH * r
        if lane is None:
            by, bh = y + RH / 2 - 0.18, 0.36
        else:
            by, bh = y + RH / 2 + 0.02, 0.32
        x = MX + m0 * MW + 0.03
        w = (m1 - m0 + 1) * MW - 0.06
        b = box(s, x, by, w, bh, label, fill=fill, color=color, size=12, shape="pentagon", inset=0.06)
        _adj(b, adj=0.12 / min(w, bh) * 100000)

    def ms(r, m, label, left=False):
        y = TOP + RH * r + RH / 2 - 0.2
        cxm = MX + m * MW + MW / 2
        _tri(s, cxm, y, 0.2, 0.18, 0, fill="base")
        if left:
            text(s, cxm - 1.35, y - 0.12, 1.22, 0.24, label, size=12, align="r", anchor="m")
        else:
            text(s, cxm + 0.14, y - 0.12, 1.3, 0.24, label, size=12, anchor="m")

    ms(0, 2, "中間報告")
    ms(0, 5, "経営会議")
    ms(0, 8, "予算編成")
    ms(0, 11, "最終報告", left=True)
    bar(0, 0, 11, "月次定例会・進捗管理", lane=1, fill="equal", color="base")
    bar(1, 0, 1, "現状診断")
    bar(1, 2, 4, "プロセス設計")
    bar(1, 5, 7, "2事業部で試行")
    bar(1, 8, 11, "全社展開")
    bar(2, 1, 2, "データ整備")
    bar(2, 3, 5, "予測モデル構築")
    bar(2, 6, 11, "精度検証・現場への定着")
    ms(3, 7, "労使協議")
    bar(3, 2, 3, "KPI設計", lane=1)
    bar(3, 4, 6, "評価制度の改定案", lane=1)
    bar(3, 8, 11, "新制度の試行運用", lane=1)
    ms(4, 9, "本稼働")
    bar(4, 0, 2, "要件定義", lane=1)
    bar(4, 3, 6, "開発", lane=1)
    bar(4, 7, 8, "テスト", lane=1)
    bar(4, 9, 11, "運用・改善", lane=1)
    policy = [
        "経営会議を節目に、計画の見直しも含め機動的に判断する",
        "2事業部で型をつくってから全社へ広げ、手戻りを防ぐ",
        "統計予測と営業見込みを組み合わせ、予測精度を65%→80%へ",
        "在庫回転日数を部門KPIに加え、賞与評価と連動させる",
        "既存の基幹システムを活かし、画面は内製で素早くつくる",
    ]
    for r, p in enumerate(policy):
        text(s, PX, TOP + RH * r + 0.05, 12.83 - PX, RH - 0.1, [(p, 1, {"bold": r in focus})], size=12, anchor="m")


# ------------------------------------------------------------ 5-8 ガントチャート
def _p5_8(deck):
    s = _new(deck, "5-8", source=SRC_Q)
    HX, HW = 0.5, 1.6
    TX = 2.2
    MW = (12.83 - TX) / 12
    TODAY = 3.4
    phases = [(1, 3, "構想策定"), (4, 8, "実行"), (9, 10, "ソフトローンチ"), (11, 12, "本格ローンチ")]
    for i, (a, b, nm) in enumerate(phases):
        x = TX + (a - 1) * MW + (0.03 if i else 0)
        w = (b - a + 1) * MW - (0.03 if i else 0) + (0.14 if i < 3 else 0)
        on = a - 1 < TODAY <= b
        _chev(s, x, 1.6, w, 0.34, nm, fill="base" if on else "bg_hi", color="white" if on else "base", first=(i == 0),
              depth=0.13, inset=0.06)
    text(s, HX, 1.6, HW, 0.34, "フェーズ", size=14, bold=True, color="base", anchor="m")
    text(s, HX, 1.97, HW, 0.22, "経過月", size=12, color="note", anchor="m")
    for m in range(12):
        text(s, TX + m * MW, 1.97, MW, 0.22, f"{m + 1}", size=12, color="note", align="c", anchor="m")
    hline(s, TX, 2.2, 12.83 - TX, color="base", wt=1.0)
    # マイルストーン行
    MY = 2.22
    MSH = 0.36
    row_header(s, HX, MY + 0.03, HW, MSH - 0.06, "マイルストーン", size=12)
    for m, lb, left in ((3, "構想の承認", False), (8, "展開可否の判定", False), (10, "本格ローンチ", False)):
        x = TX + m * MW
        box(s, x - 0.1, MY + MSH / 2 - 0.1, 0.2, 0.2, "", fill="base", shape="diamond")
        if left:
            text(s, x - 1.4, MY + 0.08, 1.26, 0.24, lb, size=12, align="r", anchor="m")
        else:
            text(s, x + 0.14, MY + 0.06, 1.62, 0.24, lb, size=12, anchor="m")
    ws = [
        ("営業・マーケ", [[(1, 3, "重点顧客・地域の定義"), (4, 8, "販促施策の設計とテスト販売"), (9, 12, "全国キャンペーン展開")],
                     [(2, 5, "代理店向け販売ツール整備"), (6, 12, "デジタル販促の強化")]]),
        ("製品開発", [[(1, 2, "顧客調査"), (3, 7, "新製品の試作・評価"), (8, 12, "量産設計・市場評価")],
                  [(4, 9, "価格体系の見直し")]]),
        ("オペレーション", [[(1, 3, "現状業務の可視化"), (4, 9, "新業務プロセスの設計・試行"), (10, 12, "全拠点へ展開")],
                     [(2, 4, "仕入先の評価"), (5, 12, "調達条件の再交渉")]]),
        ("IT・システム", [[(1, 3, "現行システム診断"), (4, 10, "受発注システムの開発"), (11, 12, "本番稼働")],
                      [(6, 12, "データ基盤の構築・移行")]]),
        ("人材・組織", [[(1, 2, "推進責任者の任命"), (3, 12, "推進人材の育成プログラム")],
                   [(5, 8, "評価制度の改定"), (9, 12, "新制度の運用")]]),
        ("PMO", [[(1, 12, "進捗管理・経営報告（月次）")], [(1, 3, "詳細計画策定"), (4, 12, "KPIモニタリング")]]),
    ]
    TOP, BOT = MY + MSH, 6.02
    RH = (BOT - TOP) / len(ws)
    for k in range(13):
        vline(s, TX + k * MW, MY, BOT - MY, color="rule", wt=0.5, dash=True)
    hline(s, TX, TOP - 0.01, 12.83 - TX, color="rule")
    BH = 0.23
    for r, (nm, lanes) in enumerate(ws):
        y = TOP + RH * r
        row_header(s, HX, y + 0.04, HW, RH - 0.08, nm)
        for li, tasks in enumerate(lanes):
            by = y + RH / 2 - BH - 0.013 if li == 0 else y + RH / 2 + 0.013
            for a, b, lb in tasks:
                if b <= TODAY:
                    f, c = "other", "white"
                elif a - 1 < TODAY:
                    f, c = "base", "white"
                else:
                    f, c = "equal", "base"
                box(s, TX + (a - 1) * MW + 0.03, by, (b - a + 1) * MW - 0.06, BH, lb, fill=f, color=c, size=12,
                    inset=0.02)
        hline(s, TX, y + RH, 12.83 - TX, color="rule")
    tx = TX + TODAY * MW
    line(s, tx, 1.98, tx, BOT + 0.04, color="emph", w=1.75, dash="dash")
    text(s, tx - 0.8, BOT + 0.04, 1.6, 0.24, "本日（10月1日）", size=12, bold=True, color="emph", align="c", anchor="m")
    _legend_row(s, 8.1, BOT + 0.04, [("完了", "other"), ("進行中", "base"), ("予定", "equal")], [1.3, 1.5, 1.2])


# ------------------------------------------------------------ 5-9 ファネル
def _p5_9(deck):
    s = _new(deck, "5-9", source=SRC,
             footnote="注：転換率は前段からの移行率。業界水準は同規模の産業機器メーカー平均。全体の受注率は3.2%（1,200件→38件）")
    FX, FW = 0.5, 4.6
    C1, C2, C3, C4 = 5.35, 6.55, 7.85, 9.15
    col_header(s, FX, 1.6, FW, "営業ファネル（2025年度）")
    for cx_, cw_, hd in ((C1, 1.05, "件数"), (C2, 1.15, "転換率"), (C3, 1.15, "業界水準")):
        text(s, cx_, 1.6, cw_, 0.3, hd, size=14, bold=True, color="base", align="r", anchor="b")
        hline(s, cx_, 1.94, cw_, color="base", wt=1.0)
    col_header(s, C4, 1.6, 12.83 - C4, "改善余地")
    stages = [
        ("リード獲得", "1,200件", "―", "―", ["展示会・Web経由の見込み度を点数化し、追う対象を絞る"]),
        ("初回商談", "480件", "40%", "45%", ["初回接触から48時間以内の訪問を徹底する"]),
        ("課題提案", "190件", "40%", "60%", ["最大のボトルネック：課題を聞き出す型がない", "業種別の提案テンプレートを整備する"]),
        ("見積提示", "95件", "50%", "55%", ["見積回答を平均5日から即日に短縮する"]),
        ("受注", "38件", "40%", "40%", ["失注理由を記録し、価格以外の要因を分析する"]),
    ]
    TOP, BOT = 2.08, 6.28
    RH = (BOT - TOP) / len(stages)
    tops = [4.6, 3.75, 2.9, 2.1, 1.4, 1.4]
    FC = FX + FW / 2
    bn = 2
    box(s, C1 - 0.1, TOP + RH * bn + 0.03, 12.83 - C1 + 0.1, RH - 0.06, "", fill="bg_hi")
    for i, (nm, n, cv, bm, imp) in enumerate(stages):
        y0, y1 = TOP + RH * i + 0.03, TOP + RH * (i + 1) - 0.03
        wt, wb = tops[i], tops[i + 1]
        _poly(s, [(FC - wt / 2, y0), (FC + wt / 2, y0), (FC + wb / 2, y1), (FC - wb / 2, y1)],
              fill="emph" if i == bn else "base", content=nm, size=14)
        on = i == bn
        text(s, C1, y0, 1.05, y1 - y0, n, size=14, bold=True, color="base", align="r", anchor="m")
        text(s, C2, y0, 1.15, y1 - y0, cv, size=14, bold=True, color="emph" if on else "base", align="r", anchor="m")
        text(s, C3, y0, 1.15, y1 - y0, bm, size=14, color="note", align="r", anchor="m")
        text(s, C4, y0, 12.83 - C4, y1 - y0, [(t, 1, {"bold": on and k == 0}) for k, t in enumerate(imp)], size=12,
             anchor="m")
        if i < len(stages) - 1:
            hline(s, C1, TOP + RH * (i + 1), 12.83 - C1, color="rule")


# ------------------------------------------------------------ 5-10 これまでと今後
def _thumb(s, x, y, w, h, kind, front=True):
    """過去資料のサムネイル風（白い紙＋簡略化した中身）"""
    box(s, x, y, w, h, "", fill="white", line="other", line_w=0.75)
    if not front:
        box(s, x + 0.12, y + 0.1, w * 0.55, 0.05, "", fill="rule")
        return
    box(s, x + 0.12, y + 0.1, w * 0.62, 0.06, "", fill="base")
    hline(s, x + 0.12, y + 0.24, w - 0.24, color="base", wt=0.5)
    iy, ih = y + 0.32, h - 0.44
    if kind == "table":
        for k in range(4):
            yy = iy + k * ih / 4
            box(s, x + 0.12, yy + 0.02, 0.36, ih / 4 - 0.05, "", fill="base")
            for j in range(3):
                box(s, x + 0.56 + j * (w - 0.7) / 3, yy + 0.06, (w - 0.7) / 3 - 0.08, 0.04, "", fill="rule")
                box(s, x + 0.56 + j * (w - 0.7) / 3, yy + 0.14, (w - 0.7) / 3 * 0.6, 0.04, "", fill="rule")
    else:
        hs = [0.35, 0.5, 0.62, 0.8, 0.95]
        bw = (w * 0.55) / len(hs)
        for k, v in enumerate(hs):
            box(s, x + 0.14 + k * bw, iy + ih * (1 - v), bw - 0.05, ih * v, "", fill="equal" if k < 4 else "base")
        for j in range(4):
            box(s, x + w * 0.62 + 0.08, iy + 0.05 + j * 0.16, w * 0.38 - 0.24, 0.04, "", fill="rule")


def _p5_10(deck):
    s = _new(deck, "5-10", source=SRC_Q)
    LX, LW = 0.5, 5.7
    RX = 7.1
    col_header(s, LX, 1.6, LW, "これまでやってきたこと")
    col_header(s, RX, 1.6, 12.83 - RX, "今後の活用方法")
    TW, TH = 2.3, 1.4
    docs = [
        (2.2, "chart", "現状診断報告書", "2025年10月", ["3年分の受注・在庫を分析", "在庫過多の要因を12に整理"]),
        (4.25, "table", "課題・対応策一覧", "2026年3月", ["課題別に対応策と担当を明記", "経営会議で10施策を承認"]),
    ]
    for y, kind, nm, when, pts in docs:
        for k in range(3):
            _thumb(s, LX + k * 0.14, y + k * 0.12, TW, TH, kind, front=(k == 2))
        tx = LX + TW + 0.28 + 0.3
        text(s, tx, y + 0.1, LX + LW - tx, 1.7,
             [(nm, 0, {"bold": True, "color": "base"}), (when, 0, {"color": "note"})] + [(p, 1) for p in pts],
             size=14, space=4)
    for y in (4.05,):
        hline(s, LX, y, LW, color="rule", dash=True)
    vline(s, 6.65, 2.1, 4.15, color="rule")
    circle_arrow(s, 6.65, 4.15, d=0.46)
    body = [
        ("次期中期経営計画（2027〜29年度）に組み込む", 1),
        ("課題一覧の12項目を中計の重点施策に位置づける", 2),
        ("在庫KPIを経営会議の月次報告に定着させる", 2),
        ("他事業部への横展開に使う", 1),
        ("診断の枠組みを産業機器事業部で再利用する", 2),
        ("2か月で診断できるテンプレートとして整備する", 2),
        ("社内の人材育成に活かす", 1),
        ("推進リーダー研修の教材として使う", 2),
        ("診断の進め方を社内講師が教えられる形にする", 2),
    ]
    body.insert(3, ("12月の経営会議で中計の骨子として決議する", 2))
    text(s, RX, 2.2, 12.83 - RX, 3.9, [(t, l, {"bold": l == 1}) for t, l in body], size=14, space=12)
