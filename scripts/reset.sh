#!/usr/bin/env bash
# reset.sh — doggies が provision した state（home / uv tool）を消し、
# `make install` を「素の環境」から検証できるようにする検証補助。
#
# 何度もテストした手元には GGML モデル・chromium 等が溜まり、
# `make install` が重い provisioning をスキップするため「fresh env なら失敗する穴」を検知
# できない。本スクリプトでそれらを消してから `make install` を回すと、素の provisioning が
# 実走して検証になる。
#
# リポジトリ内の成果物は触らない（それは `make clean` の役目）。破壊的なので必ず y/N 確認する。
#
# 使い方（make 経由を推奨）:
#   make reset                      # 全 provisioned state（確認あり）
#   make reset WHAT=models          # 音声認識モデルだけ
#   make reset WHAT="models chromium" # 複数指定
#   make reset DRY=1               # 削除せず対象だけ表示
#
# WHAT トークン: models | chromium | tool | all（既定 all、空白区切りで複数可）
# 再取得: make install。
set -uo pipefail

DRY="${DRY:-}"
WHAT="${WHAT:-all}"
case " $WHAT " in *" all "*) WHAT="models chromium tool" ;; esac

# 音声認識モデルの置き場。旧の置き場（#68 より前）も、残っていれば消す。
MODELS_DIRS=("$HOME/.doggies/models" "$HOME/.local/share/whisper-cpp/models")
PLAYWRIGHT_DIR="$HOME/Library/Caches/ms-playwright"

do_models=0 do_chromium=0 do_tool=0
for tok in $WHAT; do
  case "$tok" in
    models) do_models=1 ;;
    chromium) do_chromium=1 ;;
    tool) do_tool=1 ;;
    *) echo "reset: 不明な WHAT トークン: '$tok'（models|chromium|tool|all）" >&2; exit 2 ;;
  esac
done

human_size() { du -sh "$1" 2>/dev/null | cut -f1; }

count=0
echo "reset: 以下の doggies provisioned state を削除します（再取得は make install）。"
echo
if [ "$do_models" = 1 ]; then
  for dir in "${MODELS_DIRS[@]}"; do
    [ -e "$dir" ] || continue
    count=$((count + 1))
    echo "  [models]   $dir  ($(human_size "$dir"))  — doggies 固有（音声認識モデル）"
  done
fi
if [ "$do_chromium" = 1 ] && [ -e "$PLAYWRIGHT_DIR" ]; then
  count=$((count + 1))
  echo "  [chromium] $PLAYWRIGHT_DIR  ($(human_size "$PLAYWRIGHT_DIR"))  — ⚠ playwright 共有キャッシュ（他プロジェクトにも影響・再取得は make install）"
fi
if [ "$do_tool" = 1 ] && command -v uv >/dev/null 2>&1 && uv tool list 2>/dev/null | grep -qi '^doggies '; then
  count=$((count + 1))
  echo "  [tool]     uv tool: doggies  — CLI（再 install は make install）"
fi
echo

if [ "$count" -eq 0 ]; then
  echo "対象なし（既に素の状態）。"
  exit 0
fi

if [ -n "$DRY" ]; then
  echo "DRY: 削除しません。"
  exit 0
fi

printf "続行しますか? [y/N] "
read -r ans
case "$ans" in
  [yY]*) ;;
  *) echo "中止しました。"; exit 0 ;;
esac
echo

if [ "$do_models" = 1 ]; then
  for dir in "${MODELS_DIRS[@]}"; do
    [ -e "$dir" ] && rm -rf "$dir" && echo "removed: $dir"
  done
fi
if [ "$do_chromium" = 1 ] && [ -e "$PLAYWRIGHT_DIR" ]; then
  rm -rf "$PLAYWRIGHT_DIR" && echo "removed: $PLAYWRIGHT_DIR"
fi
if [ "$do_tool" = 1 ] && command -v uv >/dev/null 2>&1; then
  uv tool uninstall doggies >/dev/null 2>&1 \
    && echo "removed: uv tool doggies" \
    || echo "skip: uv tool doggies（未 install?）"
fi

echo
echo "reset 完了。素の環境から検証するには: make install"
