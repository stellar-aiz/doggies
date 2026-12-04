#!/usr/bin/env bash
# reset.sh — doggies が provision した state（home / docker / uv tool）を消し、
# `make install` を「素の環境」から検証できるようにする検証補助。
#
# 何度もテストした手元には GGML モデル・faster-whisper キャッシュ・chromium 等が溜まり、
# `make install` が重い provisioning をスキップするため「fresh env なら失敗する穴」を検知
# できない。本スクリプトでそれらを消してから `make install` を回すと、素の provisioning が
# 実走して検証になる（docker image は #981 S5b で compute image が退役し `make install` の
# 自動ビルド対象では無くなったが、`make container` で手動ビルドした meeting image を
# 一般的な local cleanup 用途として引き続き消せる）。
#
# リポジトリ内の成果物は触らない（それは `make clean` の役目）。破壊的なので必ず y/N 確認する。
#
# 使い方（make 経由を推奨）:
#   make reset                      # 全 provisioned state（確認あり）
#   make reset WHAT=models          # GGML モデルだけ
#   make reset WHAT="models docker" # 複数指定
#   make reset DRY=1               # 削除せず対象だけ表示
#
# WHAT トークン: models | hf | chromium | docker | tool | all（既定 all、空白区切りで複数可）
# 再取得: make install（docker image は make container）。
set -uo pipefail

CONTAINER_IMAGE="${CONTAINER_IMAGE:-doggies-shepherd-meeting}"
DRY="${DRY:-}"
WHAT="${WHAT:-all}"
case " $WHAT " in *" all "*) WHAT="models hf chromium docker tool" ;; esac

MODELS_DIR="$HOME/.local/share/whisper-cpp/models"
# faster-whisper（join STT）の HF hub キャッシュは doggies が使うモデルだけ surgical に消す
# （~/.cache/huggingface 全体は他プロジェクトの資産も含むため触らない）。
HF_DIRS=(
  "$HOME/.cache/huggingface/hub/models--kotoba-tech--kotoba-whisper-v2.0-faster"
  "$HOME/.cache/huggingface/hub/models--Systran--faster-whisper-base"
)
PLAYWRIGHT_DIR="$HOME/Library/Caches/ms-playwright"

do_models=0 do_hf=0 do_chromium=0 do_docker=0 do_tool=0
for tok in $WHAT; do
  case "$tok" in
    models) do_models=1 ;;
    hf) do_hf=1 ;;
    chromium) do_chromium=1 ;;
    docker) do_docker=1 ;;
    tool) do_tool=1 ;;
    *) echo "reset: 不明な WHAT トークン: '$tok'（models|hf|chromium|docker|tool|all）" >&2; exit 2 ;;
  esac
done

human_size() { du -sh "$1" 2>/dev/null | cut -f1; }

count=0
echo "reset: 以下の doggies provisioned state を削除します（再取得は make install）。"
echo
if [ "$do_models" = 1 ] && [ -e "$MODELS_DIR" ]; then
  count=$((count + 1))
  echo "  [models]   $MODELS_DIR  ($(human_size "$MODELS_DIR"))  — doggies 固有（GGML / listen・systap whisper）"
fi
if [ "$do_hf" = 1 ]; then
  for d in "${HF_DIRS[@]}"; do
    [ -e "$d" ] && { count=$((count + 1)); echo "  [hf]       $d  ($(human_size "$d"))  — faster-whisper（join STT）"; }
  done
fi
if [ "$do_chromium" = 1 ] && [ -e "$PLAYWRIGHT_DIR" ]; then
  count=$((count + 1))
  echo "  [chromium] $PLAYWRIGHT_DIR  ($(human_size "$PLAYWRIGHT_DIR"))  — ⚠ playwright 共有キャッシュ（他プロジェクトにも影響・再取得は make install）"
fi
if [ "$do_docker" = 1 ]; then
  if command -v docker >/dev/null 2>&1 && docker image inspect "$CONTAINER_IMAGE" >/dev/null 2>&1; then
    count=$((count + 1))
    echo "  [docker]   image $CONTAINER_IMAGE  — doggies 固有（再ビルドは make container）"
  fi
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

if [ "$do_models" = 1 ] && [ -e "$MODELS_DIR" ]; then
  rm -rf "$MODELS_DIR" && echo "removed: $MODELS_DIR"
fi
if [ "$do_hf" = 1 ]; then
  for d in "${HF_DIRS[@]}"; do
    [ -e "$d" ] && rm -rf "$d" && echo "removed: $d"
  done
fi
if [ "$do_chromium" = 1 ] && [ -e "$PLAYWRIGHT_DIR" ]; then
  rm -rf "$PLAYWRIGHT_DIR" && echo "removed: $PLAYWRIGHT_DIR"
fi
if [ "$do_docker" = 1 ] && command -v docker >/dev/null 2>&1; then
  docker image rm -f "$CONTAINER_IMAGE" >/dev/null 2>&1 \
    && echo "removed: docker image $CONTAINER_IMAGE" \
    || echo "skip: docker image $CONTAINER_IMAGE（存在しない / docker 停止）"
fi
if [ "$do_tool" = 1 ] && command -v uv >/dev/null 2>&1; then
  uv tool uninstall doggies >/dev/null 2>&1 \
    && echo "removed: uv tool doggies" \
    || echo "skip: uv tool doggies（未 install?）"
fi

echo
echo "reset 完了。素の環境から検証するには: make install"
