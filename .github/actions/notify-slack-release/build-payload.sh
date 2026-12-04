#!/usr/bin/env bash
# publish された Release を Slack へ通知する payload を組み立てて stdout へ出す。
#
# action.yml から切り出してあるのは、文面が env 変数だけでローカル再現できるようにするため
# （隣の notify-slack-failure/build-payload.sh と同じ理由）。実際の Release を publish せずに
# 確かめられる:
#
#   RELEASE_NAME='doggies desktop v0.12.0' TAG_NAME=v0.12.0 ACTOR=example-user \
#   RELEASE_URL=https://example.invalid/r SLACK_CHANNEL=C0 \
#   RELEASE_BODY="$(gh release view v0.12.0 --json body --jq .body)" \
#   ASSETS_JSON="$(gh api repos/stellar-aiz/doggies/releases/tags/v0.12.0 --jq .assets)" \
#     .github/actions/notify-slack-release/build-payload.sh
#
# 入力は環境変数のみ:
#   SLACK_CHANNEL RELEASE_NAME TAG_NAME RELEASE_URL RELEASE_BODY ACTOR ASSETS_JSON
set -euo pipefail

# Slack の制御文字だけを escape する。リンクの区切りは組み立て後に変換しない。
escape_mrkdwn() {
  jq -Rrs 'gsub("&"; "&amp;") | gsub("<"; "&lt;") | gsub(">"; "&gt;")'
}

title=${RELEASE_NAME:-}
[ -n "${title}" ] || title="${TAG_NAME}"

# リリースノートの冒頭だけを引用する。Slack へ全文を転記すると長さがチャンネルを圧迫し、
# かつ GitHub 側と二重管理になる（本文は GitHub を正本にして誘導する）。
#
# 取るのは「最初の非空パラグラフ」。見出し（`## …`）から始まるノートでは本文が無いことも
# あるので、その場合は引用を丸ごと省く（空の `> ` を出さない）。
lead=$(
  awk '
    /^[[:space:]]*$/ { if (found) exit; next }
    /^#/             { if (found) exit; next }
    { found = 1; print }
  ' <<<"${RELEASE_BODY:-}"
)
# GitHub の `**強調**` は Slack mrkdwn では `*強調*`。変換しないと `**` が生のまま出る。
lead=${lead//'**'/'*'}
# 長いノートで先頭パラグラフ自体が長い場合に備えて丸める（Slack の text 上限ではなく可読性）。
if [ "$(wc -m <<<"${lead}")" -gt 240 ]; then
  lead="$(cut -c1-240 <<<"${lead}" | head -1)…"
fi

# 切り詰めた後に escape し、&amp; などの途中で切らない。
title=$(printf '%s' "${title}" | escape_mrkdwn)
lead=$(printf '%s' "${lead}" | escape_mrkdwn)

# 配布物の案内。**利用者が押すべき 2 つだけ**に絞る（msi と .app.tar.gz は、必要な人が
# GitHub 側で選ぶ）。パターンに一致しなければその行を出さない — 嘘のリンクを出すより、
# リリースページへの誘導だけ残るほうが安全。
asset_line() {
  local pattern=$1 label=$2 name url
  name=$(jq -r --arg p "${pattern}" 'map(select(.name | test($p))) | first | .name // empty' <<<"${ASSETS_JSON:-[]}")
  [ -n "${name}" ] || return 0
  url=$(jq -r --arg n "${name}" 'map(select(.name == $n)) | first | .browser_download_url // empty' <<<"${ASSETS_JSON}")
  [ -n "${url}" ] || return 0
  printf '%s: <%s|%s>\n' "${label}" "${url}" "${name}"
}

text=":package: *${title}* をリリースしました"$'\n'"<${RELEASE_URL}|リリースノート> by ${ACTOR}"
if [ -n "${lead}" ]; then
  text+=$'\n\n'"> ${lead}"
fi
assets=$(
  asset_line 'x64-setup\.exe$' 'Windows'
  asset_line '\.dmg$' 'macOS (Apple Silicon)'
)
if [ -n "${assets}" ]; then
  text+=$'\n\n'"${assets}"
fi

# 版数・ノート本文に " や \ が入っても壊れないよう jq に組ませる（手書きの JSON 文字列
# 補間だと引用符ひとつで payload が不正になり、通知が静かに消える）。
jq -n --arg channel "${SLACK_CHANNEL}" --arg text "${text}" '{channel: $channel, text: $text}'
