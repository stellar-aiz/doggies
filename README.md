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

### 個人索引を作る

案件のルートで、調べたいことと、AI に渡してよい原本を指定します。
Doberman が1行の意味、列、キー、ビューの条件、出典を提案します。
資料の所在だけなら、資料ごとに1行とし、見出しを選べます。
原本のパス・位置・版はどの用途にも付きます。

議事録に「旧版.xlsx を使用した。」とあれば、使ったファイルを記録できます。
金額も結び付けるには「旧版.xlsx（試算!B2）を使用した。」のように
使用したセルまで同じ行で明記した原文が必要です。
提案の定義と値を確認して採用し、実際の列名を確認してから検索します。
既存の用途は `doggies doberman index` で確認できます。

```sh
doggies doberman index "承認時の試算を調べたい" --source 1_Communication/Minutes/会議.md --source 2_Data/旧版.xlsx
doggies index schema personal_evidence
doggies index query "SELECT * FROM personal_links LIMIT 10"
doggies doberman index --rebuild
```

手動で整備するのは1用途です。UTF-8 の md・txt・csv と xlsx の保存済みの値を扱います。
1回の抽出は資料32件・合計8 MiB、抽出入力は180,000バイトまでです。
`--rebuild` は個人の `MAINTENANCE.md` の宣言と同じ版の原本から読み直します。
手書きの追記は残り、抽出条件には自動で入りません。
別の用途を採用すると確認後に表・ビューと手順書を置き換えます。
未反映の表示や失敗があれば
`doggies doctor doberman` で確認してください。

#### 巡回に合わせて更新する

上の作成例に `--scope 1_Communication/Minutes --scope 2_Data` を加え、
範囲と抽出条件を確認して採用すると、各フォルダ配下で指定原本と同じ拡張子の
新規資料・訂正も対象になります。試算表の参照列がなく新規追加だけなら、
AI に渡すのは追加分だけです。既存資料も公開時に版を照合します。
訂正や参照関係の再集計では全件が抽出上限に収まる必要があります。
指定のない手順は引き続き手動です。

案件を開いたときに、保存済みの巡回結果と本人の公開版を比較します。
検索結果の `tables` で表ごとに観測時刻、更新時刻、未反映の資料を確認できます。
`fresh` でも観測後の変更は分かりません。回答には原本を照合してください。
公開に失敗したら `doggies doberman index --refresh` で再試行できます。
自動更新が手順書の置換直後に中断した場合、再試行時に旧 DB と手順書を照合し、
中断後の手修正がなければ旧手順に戻してから更新します。
手修正や移動先、旧版を確認できない場合は自動更新を止めます。
削除や範囲変更は対象を再指定し、提案を確認して採用してください。

## 開発

開発ルールと憲章は [AGENTS.md](AGENTS.md)。lint は `make lint`（push 前に hook が実行）、テストは CI。依存の更新は `make update-deps PKG=<名前>==<版>`（手順の決まりは `Makefile` のコメント）。

## リリース

1. `chore/release-vX.Y.Z` ブランチで `make release VERSION=X.Y.Z` し、PR を **Create a merge commit** でマージする
2. マージ後の main HEAD に `vX.Y.Z` の annotated tag を打って push する
3. [`desktop-release.yml`](.github/workflows/desktop-release.yml) が作る Draft Release にノートを書いて配布する
