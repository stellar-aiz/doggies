# 貢献のしかた

Doggies は Issue と Pull Request を受け付けています。受け付けと一次対応は CTO（@otiai10）が行います。

脆弱性は Issue に書かず、[SECURITY.md](SECURITY.md) の手順で報告してください。

## 設計の原則

変更は [AGENTS.md](AGENTS.md) の憲章 5 原則（confinement・provider 非依存・minimum deps / minimum license・決定論と積極的制約・observability）に沿っている必要があります。大きな変更は、先に Issue で「何に困っていて、何ができれば解決か」を相談してください。

## 開発環境

セットアップは [README.md](README.md) の「インストール」と「開発」を参照してください。PR を出す前に、手元で次を通してください。

```bash
make lint
uv run --no-sync pytest tests/ -q
```

desktop（`desktop/`）を変えたときは、`desktop/` で `npm run build` と `npm test` も通してください。

### push の前の検査

`make install-hooks`（`make install` に含まれます）で入る pre-push は、`make lint` の前に、これから push するコミットの差分・作者・ファイルのパス・コミットメッセージを [gitleaks](https://github.com/gitleaks/gitleaks) で検査します。秘密情報や顧客名が見つかると push を止め、コミット・ファイル・行・ルール名を表示します（見つけた値そのものは表示しません）。

- gitleaks が無いと push できません。macOS は `brew install gitleaks`、Windows は `winget install gitleaks` で入れてください。
- 検査するのは、push 先にまだ無いコミットです（push 先の今の状態を `git ls-remote` で確かめます）。ほかのリモートに push 済みのコミットも検査します。初めて push するリモートでは、履歴全体を検査します。merge コミットは、競合の解決などで merge のときに足した行も検査します。
- 検査しないもの: タグのメッセージとブランチ名、git がバイナリとみなすファイル（画像・UTF-16 のテキスト・Office 文書など）の中身、gitleaks が既定で除外するファイル（lock ファイル・`.svg` など）の中身。これらに顧客名を入れないよう、自分で確かめてください。
- 差分の誤検出は、表示された指紋を `.gitleaksignore` に 1 行で足して除外します（作者・パス・コミットメッセージで見つかったものは除外できないので、コミットを作り直してください）。行内の `gitleaks:allow` は効きません。除外を足したら、`.gitleaksignore` もコミットしてください（検査は作業ツリーの `.gitleaksignore` を使います）。
- 秘密情報は gitleaks の既定のルールで検査します。顧客名など、リポジトリに書けない語は、リポジトリの外に置いた gitleaks の設定ファイルで検査します。`git config doggies.leakRules <パス>` で指すと使われ、指していなければ push のたびに警告が出ます。設定ファイルは次の形にします。`[extend] useDefault = true` は必須です（無いと既定のルールが外れるため、push を止めます）。

```toml
[extend]
useDefault = true

[[rules]]
id = "client-names"
description = "顧客名"
regex = '''(?i)(zz-sample-client|ZZサンプル顧客)'''
keywords = ["zz-sample-client", "zzサンプル顧客"]
```

gitleaks の照合を通ったあと、[Claude Code](https://docs.claude.com/en/docs/claude-code/overview) の `claude` があれば、push するコミットのメッセージと追加した行を `claude -p` に読ませ、照合では拾えない内部の情報（非公開のリポジトリや Issue への参照、社内の事情や経緯、個人名、顧客が推測できる書き方）を指摘させます。照合の補助で、結果は毎回同じとは限りません。

- `claude` が無いと、この確認を飛ばしたことを表示して push を続けます。ログイン済みの `claude` を使い、API キーは要りません。
- 指摘があると、コミット・ファイル・行・理由を表示して、端末で `y/N` を 2 回聞きます。2 回とも `y` なら push を続けます（誤検出か正しい指摘かは、あなたが判断します）。確認できなかったとき（時間切れ・応答を読めない・変更が大きすぎる）も同じです。端末で聞けない push（AI のセッションからの push など）は止まります。内容を確かめてから、端末で push し直してください。
- 削除した行、バイナリの中身、push 先に既にあるコミットは読ませません。
- 組織に固有の手がかり（非公開のリポジトリ名など）は、リポジトリの外に置いたテキストファイルに書き、`git config doggies.leakReviewContext <パス>` で指すと、指示に足されます。

## ブランチとマージ

- `main` に直接コミットせず、`feat/`・`fix/`・`refactor/`・`docs/`・`chore/` などの prefix を持つブランチから PR を作ってください
- PR は **Create a merge commit** でマージします（squash / rebase merge は使いません）
- 1 つの PR は 1 つの課題に絞ってください

## DCO（Developer Certificate of Origin）

すべてのコミットに `Signed-off-by:` の行を付けてください。これは、そのコミットを [Developer Certificate of Origin 1.1](https://developercertificate.org/) に従って提供することへの同意です。`-s` を付けてコミットすると、`git config user.name` と `user.email` から自動で付きます。

```bash
git commit -s -m "fix(shepherd): ..."
```

付け忘れたときは、次のように付け直してください。

```bash
git commit --amend -s --no-edit            # 直前の 1 件
git rebase --signoff origin/main           # ブランチの全コミット
```

## ライセンス

貢献したコードは、このリポジトリと同じ [Apache License 2.0](LICENSE) で提供されたものとして扱います（Apache License 2.0 §5）。
