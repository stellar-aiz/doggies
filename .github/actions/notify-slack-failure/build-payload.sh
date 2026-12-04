#!/usr/bin/env bash
# CI 失敗を Slack へ通知する payload を組み立てて stdout へ出す（#1489）。
#
# action.yml から切り出してあるのは、文面分岐（PR の赤 / main の赤）が env 変数だけで
# ローカル再現できるようにするため。YAML に埋めると CI を回さないと検証できない。
#
# 入力は環境変数のみ:
#   GITHUB_EVENT_NAME WORKFLOW NEEDS_JSON RUN_URL RUN_NUMBER ACTOR SLACK_CHANNEL
#   PR_URL PR_NUMBER PR_TITLE   （pull_request のときだけ埋まる）
#   COMMIT_URL SHA REF_NAME     （push / schedule のとき使う）
set -euo pipefail

# Slack の制御文字だけを escape する。リンクの区切りは組み立て後に変換しない。
escape_mrkdwn() {
  jq -Rrs 'gsub("&"; "&amp;") | gsub("<"; "&lt;") | gsub(">"; "&gt;")'
}

# 失敗した job 名を needs から抽出する。job 名をハードコードすると job 追加時に取り漏らす
# （実際に ci.yml では typecheck が失敗一覧から漏れていた）。
jobs=$(jq -r '
  to_entries | map(select(.value.result == "failure") | .key) | join(" ")
' <<<"${NEEDS_JSON}")
[ -n "${jobs}" ] || jobs="unknown"

WORKFLOW=$(printf '%s' "${WORKFLOW}" | escape_mrkdwn)
REF_NAME=$(printf '%s' "${REF_NAME:-}" | escape_mrkdwn)
PR_TITLE=$(printf '%s' "${PR_TITLE:-}" | escape_mrkdwn)

run_ref="[${jobs}] — <${RUN_URL}|Run #${RUN_NUMBER}>"

# PR の赤は起票者が PR 画面で気づくが、main の赤は誰の視界にも入らない。絵文字と見出しを
# 分けて、Slack を見た瞬間にどちらか分かるようにする。太字はリンクを含めない（Slack 上で
# リンクまで太字にすると視認性が落ちる）。
if [ "${GITHUB_EVENT_NAME}" = "pull_request" ]; then
  text=":x: *${WORKFLOW} failed* ${run_ref}"$'\n'"PR: <${PR_URL}|#${PR_NUMBER} ${PR_TITLE}> by ${ACTOR}"
else
  text=":rotating_light: *${REF_NAME} is RED* — ${WORKFLOW} ${run_ref}"$'\n'"commit: <${COMMIT_URL}|${SHA:0:7}> by ${ACTOR}"
fi

# PR タイトルや commit 情報に " や \ が入っても壊れないよう jq に組ませる（手書きの JSON
# 文字列補間だと引用符ひとつで payload が不正になり、通知が静かに消える）。
jq -n --arg channel "${SLACK_CHANNEL}" --arg text "${text}" '{channel: $channel, text: $text}'
