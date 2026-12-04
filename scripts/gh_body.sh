#!/usr/bin/env bash
# 長い Issue / PR 本文を GitHub へ確実に送る（#2117）。
#
#   scripts/gh_body.sh <issue-or-pr-number> <body-file>
#
# PR も Issue も本文の更新は PATCH /repos/{owner}/{repo}/issues/{n} の 1 入口なので、
# 番号の種別は判定しない。
#
# **この端末では api.github.com への長い本文送信が落ちることがある**（HTTP 499 /
# connection reset）。閾値は硬い崖ではなく日・経路で動き、同じ日の中でも通ったり落ちたり
# する（実測: 8.7KB が通った日に 14.6KB が落ち、その夜に 11.4KB が通った）。したがって
# **必ず素で 1 回投げてから**、落ちたときだけ IPv4 固定の分割送信へ落ちる。素の試行は数秒で、
# 最初から分割に行くと 20 回の PATCH を組んで数分を溶かす（2026-09-12 に実際に溶かした）。
#
# 本スクリプトの主目的は時間短縮ではなく **黙って切れたことに気付けるようにする**ことである。
# 送信経路によらず最後に必ず本文を取得し直し、ローカルのファイルとバイト単位で照合する。
# 不一致なら非ゼロで終わる。照合を省く経路は 1 本も無い。
#
# 環境変数:
#   GH_BODY_REPO            <owner>/<repo> を明示する（既定: gh repo view で解決）
#   GH_BODY_PYTHON          使用する Python 3.8 以上の実行ファイルを明示する
#   GH_BODY_FORCE_CHUNKED   1 なら素の送信を省いて最初から分割送信する（経路が終日不調なとき）
set -euo pipefail

#: 分割送信 1 回あたりのバイト数と間隔。2026-09-03 の実測で、約 1KB を 0.25 秒間隔で書くと
#: 31KB が通った（同じ経路で素の curl -4 は 31KB が落ちる）。効いているのは総帯域ではなく
#: 1 回の write の大きさなので、curl の --limit-rate では置き換えられていない（未検証）。
CHUNK_BYTES=900
CHUNK_INTERVAL=0.25

usage() {
  echo "usage: scripts/gh_body.sh <issue-or-pr-number> <body-file>" >&2
}

NUMBER="${1:-}"
FILE="${2:-}"

if [ -z "$NUMBER" ] || [ -z "$FILE" ]; then
  usage
  exit 2
fi
if ! printf '%s' "$NUMBER" | grep -Eq '^[0-9]+$'; then
  echo "gh_body: 番号が数値ではありません: $NUMBER" >&2
  usage
  exit 2
fi
if [ ! -f "$FILE" ]; then
  echo "gh_body: 本文ファイルがありません: $FILE" >&2
  exit 2
fi

PYTHON=""
if [ -n "${GH_BODY_PYTHON:-}" ]; then
  candidates=("$GH_BODY_PYTHON")
else
  candidates=(python3 python)
fi
for candidate in "${candidates[@]}"; do
  if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    PYTHON="$candidate"
    break
  fi
done
if [ -z "$PYTHON" ]; then
  printf 'gh_body: 使える Python 3.8 以上が見つかりません（試した候補:' >&2
  printf ' %s' "${candidates[@]}" >&2
  echo '）。Python をインストールするか GH_BODY_PYTHON に実行ファイルを指定してください。Windows ではアプリ実行エイリアスも確認してください。' >&2
  exit 2
fi

REPO="${GH_BODY_REPO:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"
ENDPOINT="repos/$REPO/issues/$NUMBER"
BYTES=$(wc -c < "$FILE" | tr -d ' ')

PAYLOAD=$(mktemp)
REMOTE=$(mktemp)
trap 'rm -f "$PAYLOAD" "$REMOTE"' EXIT
"$PYTHON" -c 'import json,sys; sys.stdout.write(json.dumps({"body": open(sys.argv[1], encoding="utf-8").read()}))' \
  "$FILE" > "$PAYLOAD"

echo "gh_body: $ENDPOINT へ $BYTES バイト送ります"

send_chunked() {
  # IPv4 で TLS を直に開き、リクエストを CHUNK_BYTES ずつ送る。gh / curl が一度に書き切る
  # のを避けるのが目的なので、HTTP は手書きする（Connection: close で応答を読み切る）。
  GH_BODY_TOKEN="$(gh auth token)" "$PYTHON" - "$ENDPOINT" "$PAYLOAD" "$CHUNK_BYTES" "$CHUNK_INTERVAL" <<'PY'
import os
import socket
import ssl
import sys
import time

endpoint, payload_path, chunk_bytes, interval = sys.argv[1], sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
token = os.environ["GH_BODY_TOKEN"]
if not token:
    sys.exit("gh_body: gh auth token が空です")

with open(payload_path, "rb") as fh:
    payload = fh.read()

request = (
    f"PATCH /{endpoint} HTTP/1.1\r\n"
    "Host: api.github.com\r\n"
    f"Authorization: Bearer {token}\r\n"
    "Accept: application/vnd.github+json\r\n"
    "User-Agent: doggies-gh-body\r\n"
    "Content-Type: application/json\r\n"
    f"Content-Length: {len(payload)}\r\n"
    "Connection: close\r\n\r\n"
).encode("utf-8") + payload

# IPv6 経路は 12KB でも必ず落ちた（実測）ので AF_INET に固定する。
address = socket.getaddrinfo("api.github.com", 443, socket.AF_INET, socket.SOCK_STREAM)[0][4]
context = ssl.create_default_context()
sent = 0
with socket.create_connection(address, timeout=60) as raw:
    with context.wrap_socket(raw, server_hostname="api.github.com") as sock:
        offsets = range(0, len(request), chunk_bytes)
        for index, offset in enumerate(offsets):
            sock.sendall(request[offset : offset + chunk_bytes])
            sent += 1
            # 間隔を空けるのは次の write との間だけ。最後の 1 回のあとに待っても何も絞らず、
            # 応答を読み始めるのが CHUNK_INTERVAL ぶん遅れるだけになる。
            if index + 1 < len(offsets):
                time.sleep(interval)
        response = b""
        while True:
            received = sock.recv(65536)
            if not received:
                break
            response += received

# 「応答が無い」と「応答が失敗だった」を混ぜない。前者こそこのスクリプトが存在する理由の
# 失敗様式（送信途中で切られた）で、HTTP 0 と表示したら unknown に丸めたのと同じになる。
if not response.startswith(b"HTTP/"):
    sys.exit(
        f"gh_body: 応答なし。{sent} 回・{len(request)} バイトを送った時点で接続が切られました"
        f"（受信 {len(response)} バイト）"
    )

status = int(response.split(b" ", 2)[1])
print(f"gh_body: 分割送信 {sent} 回 → HTTP {status}", file=sys.stderr)
if not 200 <= status < 300:
    detail = response.split(b"\r\n\r\n", 1)[-1].decode("utf-8", "replace").strip().splitlines()
    sys.exit(f"gh_body: 分割送信が HTTP {status} で失敗しました: {detail[0] if detail else '(本文なし)'}")
PY
}

# 素の送信が落ちた理由を 1 ビットに丸めない。番号違いの 404・期限切れの 401・本文不正の 422 は
# 経路の問題ではないので、分割送信で粘っても通らないし、粘ったぶん「分割送信が失敗した」という
# 誤った診断が残る。GitHub が HTTP ステータスを返したなら経路は生きているので即座に落ちる。
METHOD="plain"
if [ "${GH_BODY_FORCE_CHUNKED:-}" = "1" ]; then
  echo "gh_body: GH_BODY_FORCE_CHUNKED=1 のため素の送信を省きます" >&2
  METHOD="chunked"
  send_chunked
elif ! PLAIN_ERROR=$(gh api "$ENDPOINT" -X PATCH --input "$PAYLOAD" 2>&1 >/dev/null); then
  echo "gh_body: 素の送信が失敗しました: $PLAIN_ERROR" >&2
  # 499 は「要求が送り切られる前にクライアント側の接続が閉じられた」であり、まさに落としたい
  # 経路の症状なので、他の 4xx / 5xx とは別に扱う。
  if printf '%s' "$PLAIN_ERROR" | grep -q '(HTTP 499)'; then
    echo "gh_body: HTTP 499（送信が途中で切れた）。IPv4 + 分割送信へ落ちます" >&2
  elif printf '%s' "$PLAIN_ERROR" | grep -Eq '\(HTTP [45][0-9][0-9]\)'; then
    echo "gh_body: GitHub が HTTP ステータスを返しています＝経路は生きている。要求そのものの問題なので分割送信へは落ちません" >&2
    exit 1
  else
    echo "gh_body: 応答が HTTP ステータスを伴いません。経路の問題とみて IPv4 + 分割送信へ落ちます" >&2
  fi
  METHOD="chunked"
  send_chunked
fi

# 送信経路によらず往復照合する。ここを通らずに成功を名乗る経路は無い。
# 取得結果をファイルへ落としてから渡す: ``python3 -`` はプログラム自体を stdin から読むので、
# パイプとヒアドキュメントを同時に stdin へ向けることはできない。
gh api "$ENDPOINT" > "$REMOTE"
"$PYTHON" - "$FILE" "$REMOTE" "$METHOD" <<'PY'
import json
import sys

local_path, remote_path, method = sys.argv[1], sys.argv[2], sys.argv[3]
with open(remote_path, encoding="utf-8") as fh:
    remote = json.load(fh).get("body") or ""
with open(local_path, encoding="utf-8") as fh:
    local = fh.read()

remote_bytes, local_bytes = len(remote.encode("utf-8")), len(local.encode("utf-8"))
if remote == local:
    print(f"gh_body: OK（{method}、{local_bytes} バイトが一致）")
    sys.exit(0)

print(
    f"gh_body: 不一致（{method}）。ローカル {local_bytes} バイト / リモート {remote_bytes} バイト",
    file=sys.stderr,
)
sys.exit(1)
PY
