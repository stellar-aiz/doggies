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
