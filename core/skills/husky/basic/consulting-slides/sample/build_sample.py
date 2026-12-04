"""作例：ストーリーライン（v5）→ ラフ（sample/rough/S*.py を PPTX で描く）→ ラフのゴースト → v1（@doggies ステッカー付き）→ v2（反映後）
python build_sample.py        # sample フォルダに ghost.pptx / deck_v1_review.pptx / deck_v2.pptx を出力
"""
import os, sys, subprocess
HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.join(HERE, "..")
sys.path.insert(0, KIT)
from slide_kit import *

TPL = os.path.join(KIT, "01_template.pptx")
SRC = "出所：架空のデータ（作例）"


def build(v2=False):
    d = Deck(TPL)
    d.cover_info(date="2026年10月20日")   # 表紙の「X月X日」を埋める（他社名義なら org=…, brand=False も）
    # 1 cover
    d.add("cover", title="冷凍惣菜EC直販への参入判断", subtitle="経営会議 討議資料", classification="社外秘",
          sticker="議論用", storyline=1)
    # 2 exec summary
    # 見出しラベルが「エグゼクティブサマリー」を示すので、メッセージ行には全体の結論を置く（Stellar AIz マスター）
    d.add("summary", tracker="エグゼクティブサマリー", message="競合が手薄な副菜に絞った定期便で、冷凍惣菜のEC直販に参入すべき", storyline=2, body=[
        ("原材料高で営業利益率は5年で4.3%から2.1%に半減し、同業平均を下回った", 1),
        ("量販店向けの値上げは半分しか通らなかった", 2),
        ("既存事業だけでは利益率を戻せない", 2),
        ("冷凍惣菜のEC市場は年12%で伸び、2028年に1,700億円に達する", 1),
        ("EC購入者の平均単価は店頭の1.8倍で、高価格でも売れる", 2),
        ("共働き・単身世帯の増加で、今後も成長が続く", 2),
        ("競合は主菜・低価格に集中し、「副菜×中価格」が空白地帯として残る", 1),
        ("上位4社の副菜の品ぞろえは、いずれも20品目に満たない", 2),
        ("当社の副菜は、試食調査で食感の評価が首位になった", 2),
        ("定期便は3年目に営業利益2.4億円の単年黒字となり、初期投資は6.5億円に収まる", 1),
        ("継続率が60%を下回ると、広告費を回収できない", 2),
        ("初期投資は、前回合意の上限8億円に収まる", 2),
        ("首都圏2万世帯のパイロットを承認いただき、継続率60%で全国展開を判断する", 1),
    ], source=SRC)
    # 3 background line chart
    s = d.add("body", tracker="1. 背景｜収益性の推移", storyline=3,
              message="原材料高で当社の営業利益率は5年で4.3%から2.1%に半減し、同業平均を下回った",
              chart_title="営業利益率の推移、2021-25年度", unit="単位：%", source=SRC)
    x, y, w, h = s.zone("content")
    line_chart(s, x, y, w - 0.3, h, ["2021", "2022", "2023", "2024", "2025"],
               {"当社": [4.3, 3.9, 3.1, 2.6, 2.1], "同業平均": [3.8, 3.7, 3.6, 3.5, 3.4]},
               number_format="0.0", highlight="当社" if v2 else None, colors=None if v2 else ["base", "emph2"],
               labels="last", legend=not v2)
    if not v2:
        claude_note(s, "@doggies 同業平均は線をグレーにして、当社だけ目立たせて。凡例もやめて線の右端にラベルを", x=8.6, y=2.4, w=4.2, h=0.95)
    # 4 market bar + implications
    s = d.add("chart_insight", tracker="2. 市場｜市場規模", storyline=4,
              message="冷凍惣菜のEC市場は年12%で伸び、2028年には1,700億円に達する",
              chart_title="冷凍惣菜のEC市場規模、2023-28年", unit="単位：億円", implication_head="示唆",
              implication_body=[("共働き・単身世帯の増加で、今後も年12%の成長が続く", 1),
                                ("EC購入者の平均単価は店頭の1.8倍で、高価格でも売れる", 1),
                                ("5%のシェアで2028年に売上85億円となり、量販店の縮小を補える", 1)],
              footnote="1. 2026年以降は予測", source=SRC)
    x, y, w, h = s.zone("content")
    bar_chart(s, x, y + 0.35, w - 1.0, h - 0.35, ["2023", "2024", "2025", "2026E", "2027E", "2028E"],
              {"市場規模": [960, 1080, 1210, 1360, 1520, 1700]}, highlight=5)
    pill(s, x + w - 0.45, y + 0.9, "CAGR\n+12%", w=0.85, h=0.55, fill="base", color="white")
    # 5 positioning map
    s = d.add("chart_insight", tracker="3. 勝ち筋｜競合マッピング", storyline=5,
              message="競合は主菜・低価格に集中しており、「副菜×中価格」が空白地帯として残っている",
              chart_title="冷凍惣菜ECの競合ポジショニング、2025年", unit="円の大きさ＝EC売上高", implication_head="示唆",
              implication_body=[("上位4社はすべて主菜中心で、副菜は品ぞろえが20品目に満たない", 1),
                                ("低価格帯は価格競争が激しく、後発が入る余地はない", 1),
                                ("当社は副菜の食感評価が首位で、空白地帯を狙える", 1)],
              source="出所：店頭・EC調査をもとにした架空のデータ（作例）")
    x, y, w, h = s.zone("content")
    ax, ay, aw, ah = matrix2x2(s, x, y, w, h - 0.1, "価格帯（低→高）", "品ぞろえ", xticks=("低価格", "中〜高価格"),
                               yticks=("主菜", "副菜"))
    comp = [("競合X", 0.22, 0.78, 0.95), ("競合Y", 0.38, 0.70, 0.8), ("競合Z", 0.62, 0.85, 0.7),
            ("A社", 0.15, 0.55, 0.55), ("B社", 0.78, 0.62, 0.5), ("C社", 0.30, 0.35, 0.45)]
    for nm, fx, fy, dd in comp:
        bubble(s, ax + fx * aw, ay + fy * ah, dd, nm, fill="other", size=11)
    if v2:
        box(s, ax + aw * 0.53, ay + 0.1, aw * 0.44, ah * 0.36, "", fill="bg_hi", line="emph", dash=True)
        text(s, ax + aw * 0.55, ay + 0.15, aw * 0.4, 0.3, "空白地帯：当社の狙い", size=12, bold=True, color="emph")
        bubble(s, ax + aw * 0.75, ay + ah * 0.28, 0.5, "当社", fill="emph", size=11)
    else:
        bubble(s, ax + aw * 0.75, ay + ah * 0.28, 0.5, "当社", fill="base", size=11)
        claude_note(s, "@doggies 空白地帯を点線枠で示して、『当社の狙い』と書いて。当社の円はブルーに", x=x + 0.1, y=y + 0.05,
                    w=3.6, h=0.85)
    # 6 waterfall
    s = d.add("chart_insight", tracker="4. 収益性｜3年目の損益", storyline=6,
              message="定期便は3年目に営業利益2.4億円の単年黒字となり、初期投資は6.5億円に収まる",
              chart_title="定期便モデルの3年目の損益", unit="単位：億円", implication_head="示唆",
              implication_body=[("黒字化の鍵は継続率。60%を下回ると広告費が回収できない", 1),
                                ("物流費は首都圏に絞れば売上比12%に収まる", 1),
                                ("初期投資6.5億円は、前回合意の上限8億円に収まる", 1)],
              footnote="1. 継続率60%、平均単価4,800円／回、月2回配送を前提", source="出所：社内試算（架空のデータ・作例）")
    x, y, w, h = s.zone("content")
    waterfall(s, x, y, w, h, [("売上高", 18.0, "total"), ("原価", -8.6), ("物流費", -2.2), ("広告費", -2.6),
                              ("固定費", -2.2), ("営業利益", None, "total")], number_format="0.0", total="base",
              up="base", down="other" if not v2 else "neg")
    # 7 roadmap
    s = d.add("message_only", tracker="5. 進め方｜ロードマップ", storyline=7,
              message="首都圏2万世帯のパイロットで継続率60%を確かめてから、全国展開を判断する", source=SRC)
    steps = ["準備\n2026年11〜12月", "パイロット\n2027年1〜6月", "評価・判断\n2027年7月", "全国展開\n2027年10月〜"]
    pos = chevrons(s, 2.3, 1.7, MR - 2.3, 0.7, [st.split("\n")[0] for st in steps], highlight=1 if v2 else None, size=14)
    for k, ((px, pw), nm) in enumerate(zip(pos, ["package", "target", "scale", "rocket"])):   # 矢羽の各段にアイコン（03 §4）
        icon(s, nm, px + 0.22, 1.89, size=0.32, color="white" if (v2 and k == 1) or not v2 else "base")
    rows = [("目的", ["商品と物流の準備", "継続率と獲得費の検証", "全国展開の可否を判断", "売上85億円に向け拡大"]),
            ("やること", ["副菜20品目の開発\n配送委託先の選定", "首都圏2万世帯に定期便\n毎週継続率を計測", "損益の再試算\n経営会議で判断",
                          "物流網を段階的に拡大\n品目を40に拡充"]),
            ("時期", [st.split("\n")[1] for st in steps])]
    if v2:                                     # ステッカーの指示（判断基準を書く）は、まとめ帯でなく表の行で受ける
        rows.append(("判断の基準", ["—", "継続率60%以上、獲得単価8,000円以下", "2027年7月の経営会議", "—"]))
    step = 1.1 if len(rows) <= 3 else 0.88
    yy = 2.6
    for lab, cells in rows:
        box(s, ML, yy + (step - 0.5) / 2 - 0.05, 1.6, 0.5, lab, fill="white", color="base", size=14, bold=True, line="base", shape="round")
        for (px, pw), c in zip(pos, cells):
            text(s, px + 0.1, yy, pw - 0.1, step - 0.15, [(t, 1) if c != "—" else (t, 0) for t in c.split("\n")], size=12, anchor="m",
                 color="other" if c == "—" else "text")
        yy += step
        if lab != rows[-1][0]:                 # 最終行の下には罫線を引かない
            hline(s, ML, yy - 0.08, CW, color="rule")
    if v2:
        px, pw = pos[1]
        highlight(s, px - 0.02, 1.62, pw + 0.16, yy - 1.62, color="emph")
    else:
        claude_note(s, "@doggies パイロットの段だけ強調して、判断基準（継続率60%）を下に書いて", x=8.9, y=5.2, w=3.9, h=0.8)
    return d


if __name__ == "__main__":
    sys.path.insert(0, KIT)
    import deck_log
    with deck_log.guard():
        # 【v5】ゴーストはラフ（sample/rough）を貼ったもの。ラフの画像と一覧も作り直す
        # 【v5.2】ラフ（sample/rough/S*.py）を画像と一覧にし、ラフのデッキをゴーストとして保存する
        subprocess.run([sys.executable, os.path.join(KIT, "rough.py"), "render", os.path.join(HERE, "rough")])
        subprocess.run([sys.executable, os.path.join(KIT, "rough.py"), "build", os.path.join(HERE, "rough"), os.path.join(HERE, "ghost.pptx")])
        build(False).save(os.path.join(HERE, "deck_v1_review.pptx"), overwrite=True)  # 作例は作り直す
        build(True).save(os.path.join(HERE, "deck_v2.pptx"), overwrite=True)
        print("saved ghost.pptx / deck_v1_review.pptx / deck_v2.pptx")
