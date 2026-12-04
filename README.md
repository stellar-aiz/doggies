[![CI](https://github.com/stellar-aiz/doggies/actions/workflows/ci.yml/badge.svg)](https://github.com/stellar-aiz/doggies/actions/workflows/ci.yml)

# Doggies — Hypothesis-Driven Consulting Multi-Agent System

Stellar AIZ の戦略コンサルタント向けマルチエージェント AI フレームワーク。shepherd（会議支援）/ husky（作業支援）/ doberman（計画・実績管理）の 3 匹が、プロジェクトの立ち上げから最終成果物までを支援する。

- **Desktop App**（利用者向け）: [docs/desktop-app.md](docs/desktop-app.md)
- **CLI**（開発者向け）: 以下

## 前提条件

- Python 3.12+、[uv](https://docs.astral.sh/uv/)、[Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code)
- macOS 14.2+: [docs/macos_development_setup.md](docs/macos_development_setup.md)
- Windows 11 x64: [docs/windows_development_setup.md](docs/windows_development_setup.md)

## インストール

```sh
git clone https://github.com/stellar-aiz/doggies.git && cd doggies
make install            # macOS
make install-windows    # Windows
```

## 使い方

```sh
doggies project init                        # cwd をプロジェクトにする
doggies shepherd listen                     # 会議を録音し、議事録を作る
doggies husky chat /path/to/project         # 作業を頼む
doggies doberman chat /path/to/project      # 計画・実績を管理する
doggies doberman patrol /path/to/project    # 議事録・データ・作業を整備する
doggies doctor shepherd                     # うまく動かないとき
```

詳細は各 `--help`。設定は [docs/cli-settings.md](docs/cli-settings.md)。

## 開発

開発ルールと憲章は [AGENTS.md](AGENTS.md)。lint は `make lint`（push 前に hook が実行）、テストは CI。依存の更新は `make update-deps PKG=<名前>==<版>`（手順の決まりは `Makefile` のコメント）。

## リリース

1. `chore/release-vX.Y.Z` ブランチで `make release VERSION=X.Y.Z` し、PR を **Create a merge commit** でマージする
2. マージ後の main HEAD に `vX.Y.Z` の annotated tag を打って push する
3. [`desktop-release.yml`](.github/workflows/desktop-release.yml) が作る Draft Release にノートを書いて配布する
