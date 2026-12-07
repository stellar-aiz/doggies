#!/usr/bin/env bash
# desktop に同梱する doggies core（PyInstaller onedir ツリー）を
# desktop/src-tauri/binaries/doggies に用意する（macOS / Linux。#51）。
# Windows の対は scripts/desktop-prepare-windows.ps1。
#
# tauri の build.rs は resources（tauri.conf.json5: "binaries/doggies"）の実在を前提にするが、
# このツリーは .gitignore 対象の生成物で、新しい clone / worktree には無い。
#
#   desktop-prepare.sh              常に作り直す（make desktop-prepare / desktop-build）
#   desktop-prepare.sh --if-missing 無いときだけ用意する（make desktop-dev）
#                                   worktree で main checkout にツリーがあれば copy する。
#                                   dev ビルドは同梱 core を実行しない（core_command.rs が
#                                   `uv run` を起動する）ので、copy 元が古くても動作に響かない。
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
tree_rel="desktop/src-tauri/binaries/doggies"
dest="$repo_root/$tree_rel"

if [ "${1:-}" = "--if-missing" ]; then
  if [ -x "$dest/doggies" ]; then
    echo "desktop-prepare: 既にあるので作り直さない: $tree_rel"
    exit 0
  fi
  # main checkout の解決は scripts/env-provision の _provision_sidecar と同じ。
  common="$(git rev-parse --git-common-dir)"
  case "$common" in /*) : ;; *) common="$repo_root/$common" ;; esac
  main_root="$(cd "$common/.." && pwd)"
  src="$main_root/$tree_rel"
  if [ "$src" != "$dest" ] && [ -x "$src/doggies" ]; then
    mkdir -p "$(dirname "$dest")"
    cp -Rp "$src" "$dest"
    echo "desktop-prepare: main checkout から copy した: $src -> $tree_rel"
    exit 0
  fi
  echo "desktop-prepare: $tree_rel が無いので PyInstaller でビルドする（初回だけ。約 1 分）"
elif [ $# -gt 0 ]; then
  echo "usage: $0 [--if-missing]" >&2
  exit 2
fi

# CI（.github/workflows/desktop-release.yml）と同じ spec で作る。
rm -rf dist/doggies
uv run --locked --extra build pyinstaller --noconfirm --distpath dist --workpath build scripts/doggies-desktop.spec
dist/doggies/doggies --version

# 途中で失敗しても旧ツリーを半端に壊さないよう、同じ親で stage してから差し替える。
parent="$(dirname "$dest")"
mkdir -p "$parent"
stage="$(mktemp -d "$parent/.doggies.stage-XXXXXX")"
trap 'rm -rf "$stage"' EXIT
cp -Rp dist/doggies/. "$stage/"
rm -rf "$dest"
mv "$stage" "$dest"
trap - EXIT
echo "desktop-prepare: ready: $tree_rel"
