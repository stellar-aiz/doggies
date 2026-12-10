#!/usr/bin/env bash
set -euo pipefail

# 公開リポジトリに載せるべきでないものを、push する範囲だけ検査する。git が渡す標準入力（push する
# ref の行）は 1 度だけ読めるので、変数に受けて両方の検査に同じものを渡す。
#   1. 秘密情報・顧客名の照合（gitleaks。#110）。設計は scripts/check_push_leaks.py の docstring が正本
#   2. 照合では拾えない内部の情報を Claude に読ませる補助（#111）。scripts/review_push_context.py が正本
push_refs=$(cat)
printf '%s\n' "$push_refs" | uv run --no-sync python scripts/check_push_leaks.py "$@"
printf '%s\n' "$push_refs" | uv run --no-sync python scripts/review_push_context.py "$@"

# lint / 型検査は Makefile の lint target に一本化してある（#2054）。何を回すか・なぜ回すかは
# そちらのコメントが正本（ここで列挙し直すと drift する）。
#
# ruff がここに増えたぶん push は少し遅くなる。整形は従来どおり pre-commit.sh が --fix で
# 行い、こちらは --check で「整形されていない状態が push される」のを止めるだけ。
make lint
