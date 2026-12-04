"""見本帳（02）の見出しラベルのうち、Stellar AIz の見出し（26pt）で1行に収まらないものを短くする（カテゴリを省く）"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import template_profile as tp
from pptx import Presentation

PATH = os.path.join(HERE, "..", "02_chart_patterns.pptx")
SHORT = {
    "型 1-5｜ストーリー・ロジックの流れ｜2つの箱のつなぎ（前後／空・雨／前提→結論）": "型 1-5｜2つの箱のつなぎ（前後／空・雨／前提→結論）",
    "型 1-6｜ストーリー・ロジックの流れ｜業界に働く力（PEST＋5フォース）": "型 1-6｜業界に働く力（PEST＋5フォース）",
    "型 1-7-2｜ストーリー・ロジックの流れ｜ロジックツリーを基本形の表で書く": "型 1-7-2｜ロジックツリーを基本形の表で書く",
    "型 2-3｜1次元の比較（定性）｜Good/Bad・Dos & Don'ts・陥りがちな罠と成功の鍵": "型 2-3｜Good/Bad・Dos & Don'ts・罠と成功の鍵",
    "トラッカー（左上）：型の番号｜カテゴリ｜型の名前": "見出しラベル（左上）：型の番号｜カテゴリ｜型の名前（長いものはカテゴリを省く）",
}
p = Presentation(PATH)
for s in p.slides:
    tp._rewrite_paragraphs(s._element, lambda t: SHORT.get(t, t) if t in SHORT else
                           t.replace("トラッカー（左上）：型の番号｜カテゴリ｜型の名前", SHORT["トラッカー（左上）：型の番号｜カテゴリ｜型の名前"]))
p.save(PATH)
print("見本帳の見出しラベルを短くした")
