#!/usr/bin/env bash
set -euo pipefail

# ruff check / format は --fix で working tree を書き換えうる。書き換えが
# 起きたまま commit を成立させると staged content と working tree が乖離し、
# 「古い content がコミットされ、整形差分だけ未 commit で残る」事故になる。
# staged ファイルに対して書き換えが入った場合は exit 1 で人間に再 stage を促す。
uv run --locked --extra dev python scripts/report_python_environment.py --extras dev
uv run --no-sync ruff check --fix .
uv run --no-sync ruff format .

STAGED_FILES=$(git diff --cached --name-only --diff-filter=AM)
if [ -n "$STAGED_FILES" ]; then
  # shellcheck disable=SC2086
  DIRTY=$(git diff --name-only -- $STAGED_FILES 2>/dev/null || true)
  if [ -n "$DIRTY" ]; then
    echo "" >&2
    echo "❌ ruff が staged ファイルを修正しました。再 stage してから commit してください:" >&2
    echo "" >&2
    echo "$DIRTY" | sed 's/^/  /' >&2
    echo "" >&2
    echo "  git add -u && git commit ..." >&2
    exit 1
  fi
fi

uv run --no-sync pylint --disable=all --enable=too-many-lines src/doggies
