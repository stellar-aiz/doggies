#!/usr/bin/env bash
# desktop に同梱する doggies core（PyInstaller onedir ツリー）を
# desktop/src-tauri/binaries/doggies に用意する（macOS / Linux。#51）。
# Windows の対は scripts/desktop-prepare-windows.ps1。
#
# tauri の build.rs は resources（tauri.conf.json5: "binaries/doggies"）の実在を前提にするが、
# このツリーは .gitignore 対象の生成物で、新しい clone / worktree には無い。
#
#   desktop-prepare.sh              常に作り直す（make desktop-prepare / desktop-build）
#   desktop-prepare.sh --if-missing 無いときだけビルドする（make desktop-dev）
#
# worktree で main checkout のツリーを copy する高速パスは scripts/env-provision の
# _provision_sidecar が持つ。make desktop-dev は provision の後にこの script を呼ぶ。
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
tree_rel="desktop/src-tauri/binaries/doggies"
dest="$repo_root/$tree_rel"

case "${1:-}" in
  "") ;;
  --if-missing)
    if [ -x "$dest/doggies" ]; then
      echo "desktop-prepare: 既にあるので作り直さない: $tree_rel"
      exit 0
    fi
    echo "desktop-prepare: $tree_rel が無いので PyInstaller でビルドする（初回だけ。約 1 分）"
    ;;
  *)
    echo "usage: $0 [--if-missing]" >&2
    exit 2
    ;;
esac

# CI（.github/workflows/desktop-release.yml）と同じ spec で作る。--noconfirm で前回の dist を置き換える。
uv run --locked --extra build pyinstaller --noconfirm --distpath dist --workpath build scripts/doggies-desktop.spec
dist/doggies/doggies --version

# ビルドが通ってから差し替える。dist と binaries は同じ repo 内なので mv は rename で済む。
mkdir -p "$(dirname "$dest")"
rm -rf "$dest"
mv dist/doggies "$dest"
echo "desktop-prepare: ready: $tree_rel"
