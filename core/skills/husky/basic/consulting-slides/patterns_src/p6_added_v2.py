"""p6_added_v2 — v2で見本帳に追加した4つの型（1-9・3-14・4-10・4-11）
既存の型と作りが重なる4型（意思決定ページ・リスクと対応策・シナリオ比較・バリューチェーン）は追加せず、
既存の型（3-1・3-2・3-9）のノートに応用として書いた。
各カテゴリの既存の型と同じケースを使う（数値はすべて架空）。
- カテゴリ1：中堅の食品メーカー「当社」（冷凍惣菜が主力）の EC直販参入
- カテゴリ3：中堅の食品スーパー「当社」（県内120店・会員85万人）のアプリ強化
- カテゴリ4：中堅の消費財メーカー「当社」（ホームケア・パーソナルケア）
型の考え方は consulting-pptx-skill（carnot-tech, MIT License）の型カタログを参考に、このテンプレートの部品で作り直した。"""
import sys; sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..'))
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from slide_kit import *
from p4_quant import _plot_at, _transparent

SRC = "出所：架空のデータ（型の説明用）"
CATS = {"1": "ストーリー・ロジックの流れ", "3": "2次元の比較（定性）", "4": "定量・程度の表現"}

PATTERNS = [
    {"id": "1-9", "name": "全体マップ（論点と参照ページ）",
     "layout": "message_only", },
    {"id": "3-14", "name": "柱と土台",
     "layout": "message_only", },
    {"id": "4-10", "name": "順位付き横棒＋注記",
     "layout": "chart_insight", },
    {"id": "4-11", "name": "KPI一覧（大型数値）",
     "layout": "message_only", },
]
_P = {p["id"]: p for p in PATTERNS}

MSG = {
    "1-9": "本資料は、EC直販参入の判断に必要な論点に、収益性の悪化から進め方まで順に答える",
    "3-14": "「地域で一番選ばれるスーパー」に向け、生鮮・アプリ・惣菜の柱を、データと人材の土台で支える",
    "4-10": "同じ詰め替え品でも販売チャネルで平均売価は最大1.6倍開き、値崩れはディスカウントに集中している",
    "4-11": "中計初年度は売上と海外比率が計画を上回った一方、利益率と在庫は未達で、下期はコストと在庫に集中する",
}


def _notes(pid, extra=None):
    """ノートは 05b_pattern_details.md から作る（解説の正本は05b。ここに文章を書かない）"""
    return pattern_notes(pid, MSG[pid])


def _add(deck, pid, footnote=None, source=SRC, **kw):
    p = _P[pid]
    cat = CATS[pid.split("-")[0]]
    return deck.add(p["layout"], tracker=f"型 {pid}｜{cat}｜{p['name']}", message=MSG[pid],
                    footnote=footnote, source=source, notes=_notes(pid), **kw)


def _to_back(shp):
    """塗りの帯を文字の下に回す（強調する行・列の淡い背景用）"""
    el = shp._element
    tree = el.getparent()
    tree.remove(el)
    tree.insert(2, el)
    return shp


# ------------------------------------------------------------ 1-9 全体マップ
def _p1_9(deck):
    s = _add(deck, "1-9", footnote="注：論点の番号と名前は、後続スライドのトラッカー（左上）でも同じものを使う")
    x0, rw, gap = ML, 2.6, 0.2
    ax = x0 + rw + gap
    refw = 1.4
    aw = MR - ax - refw - gap
    rx = ax + aw + gap
    top = col_header(s, ax, 1.6, aw, "本資料の答え")
    col_header(s, rx, 1.6, refw, "参照ページ", align="r")
    rows = [("論点1　なぜ今か", "原材料高で営業利益率は5年で4.3%から2.1%に半減し、既存事業だけでは戻せない",
             "根拠：有価証券報告書、同業5社の決算", "→ P.3"),
            ("論点2　どこで戦うか", "冷凍惣菜ECは年12%で伸び、競合が手薄な「副菜×中価格」が空いている",
             "根拠：業界統計、店頭・EC調査（競合6社）", "→ P.4〜5"),
            ("論点3　儲かるか", "定期便モデルなら3年目に単年黒字となり、初期投資は6.5億円に収まる",
             "根拠：社内試算（継続率60%を前提）", "→ P.6"),
            ("論点4　どう進めるか", "首都圏2万世帯のパイロットで継続率60%を確かめてから、全国展開を判断する",
             "根拠：同業B社の立ち上げ事例", "→ P.7")]
    y0 = top + 0.05
    rh = (6.2 - y0) / len(rows)
    for i, (lab, ans, basis, ref) in enumerate(rows):
        ry = y0 + i * rh
        row_header(s, x0, ry + 0.08, rw, rh - 0.16, lab)
        text(s, ax, ry + 0.14, aw, 0.6, ans, size=14, bold=True, color="base")
        text(s, ax, ry + rh - 0.42, aw, 0.3, basis, size=12, color="note")
        text(s, rx, ry, refw, rh, ref, size=14, bold=True, color="base", align="r", anchor="m")
        if i < len(rows) - 1:
            hline(s, ax, ry + rh, MR - ax)
    return s


# ------------------------------------------------------------ 3-14 柱と土台
def _p3_14(deck):
    s = _add(deck, "3-14", footnote="注：KPIは2028年度の目標値")
    x0, w = ML, CW
    box(s, x0, 1.6, w, 0.7, "目指す姿：地域で一番選ばれる食品スーパー（2028年度に営業利益率3.5%）",
        fill="base", color="white", size=14, bold=True)
    pills = [("生鮮の鮮度で選ばれる", ["産地直送の品目を2倍に増やす", "鮮度の基準を全店でそろえる"], "KPI：生鮮の売上比率 45%"),
             ("アプリで来店を増やす", ["会員85万人のうちアプリ会員を40万人に", "購買履歴に合わせたクーポンを配る"], "KPI：会員の来店頻度 月6.5回"),
             ("惣菜で食卓を支える", ["夕方の惣菜を3割増やす", "店内調理を主要50店に広げる"], "KPI：惣菜の売上 前年比+15%")]
    n, g = len(pills), 0.3
    pw = (w - g * (n - 1)) / n
    py, ph = 2.5, 2.55
    for i, (head, items, kpi) in enumerate(pills):
        px = x0 + i * (pw + g)
        box(s, px, py, pw, 0.5, f"柱{i + 1}　{head}", fill="bg_hi", color="base", size=14, bold=True)
        text(s, px + 0.1, py + 0.65, pw - 0.2, 1.2, [(t, 1) for t in items], size=14)
        hline(s, px + 0.1, py + 1.95, pw - 0.2)
        text(s, px + 0.1, py + 2.03, pw - 0.2, 0.45, kpi, size=14, bold=True, color="base")
        vline(s, px, py + 0.5, ph - 0.5, color="rule")
        vline(s, px + pw, py + 0.5, ph - 0.5, color="rule")
    bases = ["土台1　データ基盤：POS・アプリ・在庫のデータを1つにつなぎ、全ての柱で同じ数字を見る",
             "土台2　店舗の人材：鮮度管理・調理・アプリ案内を担う店舗リーダーを120店に1人ずつ育てる"]
    by = py + ph + 0.15
    for k, b in enumerate(bases):
        box(s, x0, by + k * 0.5, w, 0.42, b, fill="equal", color="base", size=14, bold=True, align="l", inset=0.15)
    return s


# ------------------------------------------------------------ 4-10 順位付き横棒＋注記
def _p4_10(deck):
    s = _add(deck, "4-10", footnote="注：当社の詰め替え用柔軟剤（同一SKU）の店頭平均売価。POSデータ（2025年度、各チャネル上位20社）",
             chart_title="詰め替え用柔軟剤（同一SKU）の販売チャネル別 平均売価、2025年度", unit="単位：円（税抜）")
    zx, zy, zw, zh = s.zone("content")
    data = [("コンビニ", 398), ("食品スーパー", 312), ("総合スーパー", 305), ("ドラッグストア", 289),
            ("ホームセンター", 276), ("ネット通販", 262), ("ディスカウント", 248)]
    cats = [d[0] for d in data]
    vals = [d[1] for d in data]
    frame = (zx, zy, zw, zh)
    inner = (zx + 1.75, zy + 0.05, zw - 3.0, zh - 0.1)
    ch = bar_chart(s, *frame, cats, {"平均売価": vals}, horizontal=True, gap=55, size=12)
    for k, pt in enumerate(ch.plots[0].series[0].points):  # メッセージが指す1本だけ emph、他は other
        if k < len(data):
            pt.format.fill.solid(); pt.format.fill.fore_color.rgb = rgb("emph" if k == len(data) - 1 else "other")
    _plot_at(ch, frame, inner)
    _transparent(ch)
    ch.value_axis.minimum_scale = 0
    ch.value_axis.maximum_scale = 450
    ix, iy, iw, ih = inner
    band = ih / len(data)
    px = ix + iw + 0.55
    pill(s, px, iy + band * 0.5, "基準の1.6倍", w=1.15, fill="bg_hi")
    pill(s, px, iy + band * (len(data) - 0.5), "基準", w=1.15, fill="emph", color="white")
    line(s, px, iy + band * 0.5 + 0.16, px, iy + band * (len(data) - 0.5) - 0.16, color="note", w=0.75, arrow="start")
    s.fill("implication_head", "示唆")
    s.fill("implication_body", [("ディスカウントの売価は、特売の回数が他チャネルの3倍あることで下がっている", 1),
                                ("ディスカウントの売価が下がるほど、ドラッグストアからの値下げ要請が強まる", 1),
                                ("ディスカウント向けは容量違いの専用品に切り替え、同じSKUで価格を比べられないようにする", 1)])
    return s


# ------------------------------------------------------------ 4-11 KPI一覧（大型数値）
def _p4_11(deck):
    s = _add(deck, "4-11", footnote="注：営業利益率＝営業利益÷売上高。在庫回転日数＝期末在庫÷売上原価×365。いずれも2026年度上期の実績")
    kpis = [("売上高", "2,720億円", "計画 2,680億円（+1.5%）", False,
             ["海外の洗剤が計画を+60億円", "国内の数量減は計画内"]),
            ("海外売上比率", "24%", "計画 22%（+2pt）", False,
             ["東南アジアの店舗が1.4倍", "為替の追い風は+0.5pt"]),
            ("営業利益率", "6.8%", "計画 7.5%（▲0.7pt）", True,
             ["原料高が想定より▲25億円", "販促費が売上比で+0.4pt"]),
            ("在庫回転日数", "68日", "計画 55日（13日悪化）", True,
             ["新商品の立ち上げ在庫", "支店の追加発注が続いた"])]
    nxt = ["海外の販路拡大を続ける", "現地の生産委託先を1社増やす",
           "原料の長期契約で▲10億円を取り戻す", "立ち上げ在庫に上限を設け、50日に戻す"]
    n, g = len(kpis), 0.3
    w = (CW - g * (n - 1)) / n
    for i, (label, val, plan, bad, why) in enumerate(kpis):
        x = ML + i * (w + g)
        t = col_header(s, x, 1.95, w, label)
        text(s, x, t + 0.05, w, 0.8, val, size=36, bold=True, color="neg" if bad else "base", anchor="m")
        text(s, x, t + 0.9, w, 0.35, plan, size=14, bold=True, color="neg" if bad else "text")
        hline(s, x, t + 1.35, w)
        text(s, x, t + 1.42, w, 0.3, "差の主因", size=12, bold=True, color="note")
        text(s, x, t + 1.72, w, 0.7, [(r, 1) for r in why], size=14)
        hline(s, x, t + 2.55, w)
        text(s, x, t + 2.62, w, 0.3, "下期の打ち手", size=12, bold=True, color="note")
        text(s, x, t + 2.95, w, 0.6, [(nxt[i], 1)], size=14, bold=bad, color="base" if bad else "text")
    legend(s, 11.4, 1.6, [("計画未達", "neg")], size=12)
    return s


BUILDERS = {"1-9": _p1_9, "3-14": _p3_14, "4-10": _p4_10, "4-11": _p4_11}


def build(deck):
    for pid, f in BUILDERS.items():
        f(deck)


if __name__ == "__main__":
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    d = Deck(os.path.join(here, "..", "01_template.pptx"))
    build(d)
    d.save(os.path.join(here, "..", "p6_added_v2_preview.pptx"))
