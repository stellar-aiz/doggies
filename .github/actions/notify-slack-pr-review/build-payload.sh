#!/usr/bin/env bash
# PR のコメント・レビューを Slack へ通知する payload を組み立てて stdout へ出す（#2891）。
#
# action.yml から切り出してあるのは、文面分岐（コメント / レビュー 3 状態）が env 変数だけで
# ローカル再現できるようにするため。YAML に埋めると CI を回さないと検証できない。
#
# 入力は環境変数のみ:
#   EVENT_NAME     issue_comment | pull_request_review
#   SLACK_CHANNEL PR_NUMBER PR_TITLE PR_URL ACTOR
#   BODY           コメント本文 / レビュー本文（空でもよい）
#   TARGET_URL     コメント / レビューの html_url
#   REVIEW_STATE   pull_request_review のときだけ（approved | changes_requested | commented）
set -euo pipefail

# 見出しは事象と状態で決める。Slack を見た瞬間に「変更を要求」だけ目に入るように絵文字を分ける。
# webhook の review.state は小文字だが REST API は大文字で返すので、小文字に寄せてから分岐する。
case "${EVENT_NAME:-}:$(tr '[:upper:]' '[:lower:]' <<<"${REVIEW_STATE:-}")" in
  issue_comment:*)                       head=":speech_balloon: *コメント*" ;;
  pull_request_review:changes_requested) head=":no_entry: *変更を要求*" ;;
  pull_request_review:approved)          head=":white_check_mark: *Approve*" ;;
  pull_request_review:commented)         head=":eyes: *レビューコメント*" ;;
  pull_request_review:*)                 head=":eyes: *レビュー（${REVIEW_STATE:-unknown}）*" ;;
  *)
    echo "build-payload: unsupported EVENT_NAME: ${EVENT_NAME:-}" >&2
    exit 1
    ;;
esac
case "${EVENT_NAME}" in
  issue_comment) target_label="コメントを開く" ;;
  *) target_label="レビューを開く" ;;
esac

# 文面と JSON は 1 回の jq で組む。本文に " や \ が入っても壊れないよう文字列補間を手書きしない
# （引用符ひとつで payload が不正になり、通知が静かに消える）。
# Slack の mrkdwn は & < > を制御文字として読む（#2560 と同じ穴）。本文とタイトルは escape する。
# 本文は 200 文字で切り詰める。切り詰めは escape の前に行う（&amp; の途中で切らない）。
# 本文が空のレビュー（行コメントだけの提出）は本文の行を足さない。
jq -n \
  --arg channel "${SLACK_CHANNEL}" --arg head "${head}" --arg label "${target_label}" \
  --arg number "${PR_NUMBER}" --arg title "${PR_TITLE}" --arg url "${PR_URL}" \
  --arg actor "${ACTOR}" --arg body "${BODY:-}" --arg target "${TARGET_URL}" '
  def esc: gsub("&"; "&amp;") | gsub("<"; "&lt;") | gsub(">"; "&gt;");
  ($body | gsub("\r\n"; "\n") | sub("\n+$"; "")
    | if length > 200 then .[0:200] + "…" else . end | esc) as $excerpt
  | {channel: $channel,
     text: ($head + " <" + $url + "|#" + $number + " " + ($title | esc) + "> by " + $actor
            + (if $excerpt == "" then "" else "\n" + $excerpt end)
            + "\n<" + $target + "|" + $label + ">")}'
