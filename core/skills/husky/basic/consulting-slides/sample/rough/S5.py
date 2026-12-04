# ラフ S5：3. 勝ち筋｜競合マッピング
# 論理：比較（競合6社を価格帯×主菜／副菜の2軸に置く）
# 図のイメージ：2×2に競合6社を売上の大きさの円で置き、主菜・低価格側に固まるのを見る。副菜×中〜高価格を淡い枠で囲み、強調色の当社の円に目が行く
LAYOUT = "chart_insight"
FIELDS = dict(
    tracker="3. 勝ち筋｜競合マッピング",
    message="競合は主菜・低価格に集中しており、「副菜×中価格」が空白地帯として残っている",
    chart_title="冷凍惣菜ECの競合ポジショニング、2025年", unit="円の大きさ＝EC売上高",
    implication_head="示唆",
    implication_body=[("上位4社はすべて主菜中心で、副菜は品ぞろえが20品目に満たない", 1),
                      ("低価格帯は価格競争が激しく、後発が入る余地はない", 1),
                      ("当社は副菜の食感評価が首位で、空白地帯を狙える", 1)],
    source="出所：店頭・EC調査をもとにした架空のデータ（作例）",
)


def draw(s):
    x, y, w, h = s.zone("content")
    ax, ay, aw, ah = matrix2x2(s, x, y, w, h - 0.1, "価格帯（低→高）", "品ぞろえ", xticks=("低価格", "中〜高価格"),
                               yticks=("主菜", "副菜"))
    for nm, fx, fy, dd in [("競合X", 0.22, 0.78, 0.95), ("競合Y", 0.38, 0.70, 0.8), ("競合Z", 0.62, 0.85, 0.7),
                           ("A社", 0.15, 0.55, 0.55), ("B社", 0.78, 0.62, 0.5), ("C社", 0.30, 0.35, 0.45)]:
        bubble(s, ax + fx * aw, ay + fy * ah, dd, nm, fill="other", size=11)
    box(s, ax + aw * 0.53, ay + 0.1, aw * 0.44, ah * 0.36, "", fill="bg_hi", line="emph", dash=True)
    text(s, ax + aw * 0.55, ay + 0.15, aw * 0.4, 0.3, "空白地帯：当社の狙い", size=12, bold=True, color="emph")
    bubble(s, ax + aw * 0.75, ay + ah * 0.28, 0.5, "当社", fill="emph", size=11)
