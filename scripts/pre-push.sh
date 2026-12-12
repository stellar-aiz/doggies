#!/usr/bin/env bash
set -euo pipefail

# 公開リポジトリに載せるべきでないもの（秘密情報・顧客名）を、push する範囲だけ検査する（#110）。
# git が渡す標準入力（push する ref の行）は、この検査だけが読む。設計は
# scripts/check_push_leaks.py の docstring が正本。
uv run --no-sync python scripts/check_push_leaks.py "$@"

# lint / 型検査は Makefile の lint target に一本化してある（#2054）。何を回すか・なぜ回すかは
# そちらのコメントが正本（ここで列挙し直すと drift する）。
#
# ruff がここに増えたぶん push は少し遅くなる。整形は従来どおり pre-commit.sh が --fix で
# 行い、こちらは --check で「整形されていない状態が push される」のを止めるだけ。
make lint
