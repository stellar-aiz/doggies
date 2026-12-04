#!/usr/bin/env bash
# macOS 配布物のコード署名の「封印」を検証する（#1726）。
#
# 引数に取った配布物（`.dmg` / `.app.tar.gz` / `.app`）の中の `.app` に対して
# `codesign --verify --deep --strict` を実行し、1 つでも失敗したら非 0 で終了する。
# desktop-release.yml が Draft Release 作成の**前**に呼び、封印の壊れた配布物が
# ユーザーへ出るのを止めるゲートとして使う。
#
# ビルド中間物ではなく**配布する実体**を検証するのが要点である。v0.7.0 の実機失敗
# （2026-08-12）の機構は最小再現で次のとおり確定している: codesign はディスク上の
# ファイル名をそのまま封印する（正規化しない）が、HFS+ の DMG へ入れると NFC の
# 日本語名が NFD へ変換される。結果、封印（NFC）と実体（NFD）が食い違い、同一ファイルが
# `file added` と `file missing` の両方に出て「アプリが壊れています」になる。名前が ASCII
# だけなら NFC と NFD が同一表現なのでこの経路では壊れない。
#
# あわせて `.app` の `Info.plist` に必須の privacy usage description が非空で残っていることも
# 検査する（#2190）。欠けると macOS TCC がダイアログを出さずにマイクを拒否し、listen が
# 無音のまま完走する。source の設定ではなく配布実体を見るのは、Tauri の merge や packaging の
# 漏れも止めるためで、封印検証と同じ理由である。
#
# `.dmg` と `.app.tar.gz` の両方を検証する。v0.7.0 の Draft Release では実測で両方が
# 壊れていた。`.app.tar.gz` は HFS+ を通らないはずなので、そちらが壊れた経路は
# 未解明である（#1726 の PR 参照）。どの中間物が犯人かを推定して 1 つだけ検証するより、
# 配布する 2 つをそのまま検証するほうが確実である。
#
# 引数 0 個はエラーにする。desktop-release.yml では tauri-action の artifactPaths から
# 検証対象を組むので、「ビルドが何も作らなかった」ケースをゲートの成功として
# 見逃さないための保険である（release 系入力を渡さない tauri-action は成果物 0 個でも
# エラーにせず成功で返る）。
set -euo pipefail

if [ $# -eq 0 ]; then
  echo "usage: $(basename "$0") <artifact>... (.dmg / .app.tar.gz / .app)" >&2
  echo "error: 検証対象が 1 つも渡されていない" >&2
  exit 1
fi

failed=0
# EXIT trap でまとめて後始末する（検証が非 0 で抜けてもマウントを残さない）。
mounts=()
tempdirs=()

cleanup() {
  local mnt dir
  for mnt in ${mounts+"${mounts[@]}"}; do
    hdiutil detach "$mnt" >/dev/null 2>&1 || hdiutil detach "$mnt" -force >/dev/null 2>&1 || true
  done
  for dir in ${tempdirs+"${tempdirs[@]}"}; do
    # detach が通常・-force とも失敗するとマウント済みの mountpoint に rm がかかって
    # 非 0 になる。EXIT trap の中でも errexit は生きているので、後始末の失敗が検証結果
    # （$failed から決まる終了コード）を上書きしないよう明示的に無視する。
    rm -rf "$dir" || true
  done
}
trap cleanup EXIT

# 単一の .app を検証する。codesign の出力（`file added` / `file missing` の一覧）は
# stderr に出るので、原因の当たりが付くようそのままログへ流す。
verify_app() {
  local app="$1" label="$2"
  echo "::group::codesign --verify --deep --strict: ${label}"
  if codesign --verify --deep --strict --verbose=2 "$app" 2>&1; then
    echo "OK: ${label}"
  else
    echo "FAILED: ${label} — 封印と実体が食い違っている"
    failed=1
  fi
  echo "::endgroup::"
  verify_privacy_keys "$app" "$label"
  verify_icon_assets "$app" "$label"
}

# 必須の privacy usage description が非空で存在するかを検査する（#2190）。
verify_privacy_keys() {
  local app="$1" label="$2" key value
  for key in NSMicrophoneUsageDescription; do
    if value="$(plutil -extract "$key" raw -o - "$app/Contents/Info.plist" 2>/dev/null)" && [ -n "$value" ]; then
      echo "OK: ${label} — ${key}"
    else
      echo "FAILED: ${label} — Info.plist に ${key} が無いか空（macOS がマイクを無言で拒否する）"
      failed=1
    fi
  done
}

# Tauri は古い Xcode で .icon のコンパイルを省略しても成功する（#1078）。
# 署名が正常でも二重枠へ退行するため、配布する実体の両形式を必須にする。
verify_icon_assets() {
  local app="$1" label="$2" name
  if name="$(plutil -extract CFBundleIconName raw -o - "$app/Contents/Info.plist" 2>/dev/null)" \
    && [ "$name" = "Icon" ] \
    && [ -s "$app/Contents/Resources/Assets.car" ] \
    && [ -s "$app/Contents/Resources/icon.icns" ]; then
    echo "OK: ${label} — icon assets (CFBundleIconName=${name}, Assets.car, icon.icns)"
  else
    echo "FAILED: ${label} — icon assets が欠落（CFBundleIconName=Icon / Assets.car / icon.icns が必須。Xcode 26+ で再ビルド）"
    failed=1
  fi
}

# マウント / 展開したディレクトリの直下から .app を 1 つ見つけて検証する。
# .dmg / .app.tar.gz は「実体を取り出す手段」だけが違い、その後は同じ扱いになる。
verify_dir() {
  local dir="$1" label="$2" app
  app="$(find "$dir" -maxdepth 1 -name '*.app' -print -quit)"
  if [ -z "$app" ]; then
    echo "FAILED: ${label} — 直下に .app が無い"
    failed=1
    return
  fi
  verify_app "$app" "${label} → $(basename "$app")"
}

verify_dmg() {
  local dmg="$1" mnt
  mnt="$(mktemp -d)"
  mounts+=("$mnt")
  tempdirs+=("$mnt")
  echo "mounting ${dmg} at ${mnt}"
  hdiutil attach "$dmg" -nobrowse -readonly -mountpoint "$mnt" >/dev/null
  verify_dir "$mnt" "$(basename "$dmg")"
}

verify_tarball() {
  local tarball="$1" dir
  dir="$(mktemp -d)"
  tempdirs+=("$dir")
  echo "extracting ${tarball} into ${dir}"
  tar xzf "$tarball" -C "$dir"
  verify_dir "$dir" "$(basename "$tarball")"
}

for artifact in "$@"; do
  if [ ! -e "$artifact" ]; then
    echo "FAILED: ${artifact} — 検証対象が存在しない" >&2
    failed=1
    continue
  fi
  case "$artifact" in
    *.dmg) verify_dmg "$artifact" ;;
    *.app.tar.gz) verify_tarball "$artifact" ;;
    *.app) verify_app "$artifact" "$(basename "$artifact")" ;;
    *)
      echo "FAILED: ${artifact} — 未対応の拡張子（.dmg / .app.tar.gz / .app のみ）" >&2
      failed=1
      ;;
  esac
done

if [ "$failed" -ne 0 ]; then
  echo "macOS artifact verification failed" >&2
  exit 1
fi
echo "all artifacts passed codesign, privacy key and icon asset verification"
