#!/usr/bin/env bash
# 同梱 Codex CLI の smoke（#3637）。desktop-sidecar-ci.yml と desktop-release.yml の両方が呼ぶ。
#
# 使い方: scripts/smoke-codex-runtime.sh <PyInstaller onedir の doggies 実行ファイル>
#
# 1. 配布物そのもので scripts/smoke_codex_runtime.py を実行し、成功することを確かめる。
# 2. 配布物を一時ディレクトリへ丸ごとコピーし、そのコピーからメタデータ・CLI・付随資源を
#    1 つずつ外して smoke が非ゼロで落ち、欠落したファイル名を出すことを確かめる
#    （smoke 自体が欠落を見逃さないことの検査。元の配布物には触れない）。
set -euo pipefail

if [ "$#" -ne 1 ]; then
  echo "usage: $0 <dist/doggies/doggies[.exe]>" >&2
  exit 2
fi

smoke="$(cd "$(dirname "$0")" && pwd)/smoke_codex_runtime.py"
bin_name="$(basename "$1")"
tree="$(cd "$(dirname "$1")" && pwd)"

echo "== bundled codex runtime: $tree"
"$tree/$bin_name" tool exec --python "$smoke"

# 削除・移動の前に、対象の絶対パスを解決して検証する。作業用ディレクトリは明示した一時領域の
# 直下に task 専用の接頭辞で作り、解決後もその直下の子であること（一時領域そのものや外でないこと）を
# 確かめてから、cleanup の登録とコピーを行う。
temp_base="$(cd "${TMPDIR:-${TEMP:-/tmp}}" && pwd -P)"
prefix="doggies-codex-smoke."
work="$(mktemp -d "$temp_base/${prefix}XXXXXX")"
work="$(cd "$work" && pwd -P)"
case "$work" in
  "$temp_base/$prefix"?*) ;;
  *)
    echo "smoke-codex-runtime: 作業ディレクトリが一時領域の配下でない: $work（一時領域: $temp_base）" >&2
    exit 1
    ;;
esac
if [ "$(dirname "$work")" != "$temp_base" ]; then
  echo "smoke-codex-runtime: 作業ディレクトリが一時領域の直下の子でない: $work" >&2
  exit 1
fi
trap 'rm -rf -- "$work"' EXIT
cp -a "$tree" "$work/doggies"
copy_bin="$work/doggies/$bin_name"
pkg="$work/doggies/_internal/codex_cli_bin"
codex_exe="bin/codex"
[ -f "$pkg/bin/codex.exe" ] && codex_exe="bin/codex.exe"

# $1 を外した状態で smoke が非ゼロになり、出力に $1 の名前が出ることを確かめてから元に戻す。
expect_missing() {
  local target="$1"
  mv "$pkg/$target" "$pkg/$target.removed"
  local out status=0
  out="$("$copy_bin" tool exec --python "$smoke" 2>&1)" || status=$?
  mv "$pkg/$target.removed" "$pkg/$target"
  echo "$out"
  if [ "$status" -eq 0 ]; then
    echo "smoke-codex-runtime: $target を外しても smoke が成功した（欠落を検知できない）" >&2
    exit 1
  fi
  if ! grep -qF "$(basename "$target")" <<<"$out"; then
    echo "smoke-codex-runtime: $target の欠落が出力に名指しされていない" >&2
    exit 1
  fi
  echo "== missing $target -> exit $status (expected)"
}

expect_missing "codex-package.json"
expect_missing "$codex_exe"
expect_missing "codex-resources"
expect_missing "codex-path"
