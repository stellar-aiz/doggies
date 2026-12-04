#!/bin/sh
# Stellar AIz のマスターが更新されたときに、テンプレート・見本帳・作例をまとめて作り直す
#   sh brand/rebuild_stellar.sh 新しいマスターのPPTX
# 色の役割は 10_house_rules.md §0 の表と同じ。変えるときは、ここと表の両方を直す。
set -e
cd "$(dirname "$0")/.."
SRC="$1"
[ -n "$SRC" ] || { echo "使い方：sh brand/rebuild_stellar.sh 新しいマスターのPPTX"; exit 1; }
python deck_tools.py adopt "$SRC" --base brand/base_01_template.pptx \
  --color base=051C2A --color emph=3B82F6 --color emph2=74A7F8 --color equal=A7C4F2 \
  --color bg_hi=D8E6FD --color bg_soft=F3F6FA --color other=8A97A1 --color rule=D9D9D9 \
  --color note=6B7280 --color text=000000 --color neg=EF4444 --color good=10B981 --color warn=F59E0B
python brand_master.py "$SRC"
python deck_tools.py reskin brand/base_02_chart_patterns.pptx 02_chart_patterns.pptx
python brand/fix_pattern_labels.py
python sample/build_sample.py
python deck_tools.py profile-check
python deck_tools.py preview preview.pptx
echo "次：python deck_tools.py render preview.pptx out/ と render 01_template.pptx out/ で画像にして、人の合意を取る"
