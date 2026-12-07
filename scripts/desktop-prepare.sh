#!/usr/bin/env bash
# desktop に同梱する doggies core（PyInstaller onedir ツリー）を
# desktop/src-tauri/binaries/doggies に用意する（macOS / Linux。#51）。
# Windows の対は scripts/desktop-prepare-windows.ps1。
#
# release ビルドでは、tauri の build.rs が resources（tauri.conf.json5: "binaries/doggies"）の
# 実在を前提にする。このツリーは .gitignore 対象の生成物で、新しい clone / worktree には無い。
#
# 引数は取らず、常に作り直す（make desktop-prepare / desktop-build）。
#
# 開発の起動（make desktop-dev）はこのツリーを要求しないので、この script を呼ばない
# （desktop/src-tauri/tauri.local-dev.conf.json が開発ビルドの resources を外す）。
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
tree_rel="desktop/src-tauri/binaries/doggies"
dest="$repo_root/$tree_rel"

if [ "$#" -ne 0 ]; then
  echo "usage: $0" >&2
  exit 2
fi

# CI（.github/workflows/desktop-release.yml）と同じ spec で作る。--noconfirm で前回の dist を置き換える。
uv run --locked --extra build pyinstaller --noconfirm --distpath dist --workpath build scripts/doggies-desktop.spec
dist/doggies/doggies --version

# ビルドが通ってから差し替える。dist と binaries は同じ repo 内なので mv は rename で済む。
mkdir -p "$(dirname "$dest")"
rm -rf "$dest"
mv dist/doggies "$dest"
echo "desktop-prepare: ready: $tree_rel"
