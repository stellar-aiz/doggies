#!/usr/bin/env bash
set -euo pipefail

# lint / 型検査は Makefile の lint target に一本化してある（#2054）。何を回すか・なぜ回すかは
# そちらのコメントが正本（ここで列挙し直すと drift する）。
#
# ruff がここに増えたぶん push は少し遅くなる。整形は従来どおり pre-commit.sh が --fix で
# 行い、こちらは --check で「整形されていない状態が push される」のを止めるだけ。
make lint
