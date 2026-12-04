# ラフ S7：5. 進め方｜ロードマップ
# 論理：順序（4段階の目的・やること・時期・判断の基準）
# 図のイメージ：準備→パイロット→評価・判断→全国展開の矢羽を左から追い、各段の真下に4行を行見出しつきで置く。パイロットの列だけ濃く塗って枠で囲む
LAYOUT = "message_only"
FIELDS = dict(
    tracker="5. 進め方｜ロードマップ",
    message="首都圏2万世帯のパイロットで継続率60%を確かめてから、全国展開を判断する",
    source="出所：架空のデータ（作例）",
)


def draw(s):
    steps = [("準備", "2026年11〜12月"), ("パイロット", "2027年1〜6月"), ("評価・判断", "2027年7月"), ("全国展開", "2027年10月〜")]
    pos = chevrons(s, 2.3, 1.7, MR - 2.3, 0.7, [a for a, _ in steps], highlight=1, size=14)
    # 並列の見出し（矢羽の各段）には、アイコンを全段にそろえて付ける（03 §4・11 R11）
    for k, ((px, pw), nm) in enumerate(zip(pos, ["package", "target", "scale", "rocket"])):
        icon(s, nm, px + 0.22, 1.89, size=0.32, color="white" if k == 1 else "base")
    rows = [("目的", ["商品と物流の準備", "継続率と獲得費の検証", "全国展開の可否を判断", "売上85億円に向け拡大"]),
            ("やること", ["副菜20品目の開発\n配送委託先の選定", "首都圏2万世帯に定期便\n毎週継続率を計測", "損益の再試算\n経営会議で判断",
                          "物流網を段階的に拡大\n品目を40に拡充"]),
            ("時期", [b for _, b in steps]),
            ("判断の基準", ["—", "継続率60%以上、獲得単価8,000円以下", "2027年7月の経営会議", "—"])]
    step, yy = 0.88, 2.6
    for lab, cells in rows:
        box(s, ML, yy + (step - 0.5) / 2 - 0.05, 1.6, 0.5, lab, fill="white", color="base", size=14, bold=True, line="base",
            shape="round")
        for (px, pw), c in zip(pos, cells):
            text(s, px + 0.1, yy, pw - 0.1, step - 0.15, [(t, 1) if c != "—" else (t, 0) for t in c.split("\n")], size=12,
                 anchor="m", color="other" if c == "—" else "text")
        yy += step
        if lab != rows[-1][0]:
            hline(s, ML, yy - 0.08, CW, color="rule")
    px, pw = pos[1]
    highlight(s, px - 0.02, 1.62, pw + 0.16, yy - 1.62, color="emph")
