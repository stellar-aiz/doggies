# セキュリティ

## 脆弱性の報告

脆弱性は、公開の Issue・PR・ディスカッションに書かず、GitHub の非公開の脆弱性報告で知らせてください。

1. このリポジトリの **Security** タブを開く
2. **Report a vulnerability** を押し、内容を書いて送る

報告には、次の情報があると調べやすくなります。

- 影響を受ける版（`doggies --version`、または desktop アプリの版）と OS
- 再現の手順と、起きること・期待したこと
- 想定される影響（読めてはいけないファイルが読める、など）

Doggies は、LLM を利用者のプロジェクトの外に到達させないこと（confinement）を製品の価値にしています。隔離を越えられる問題は、特に重く扱います。

## 受け付けと対応

報告は CTO（@otiai10）が受け付け、対応します。修正を出すまでの調整は、報告のスレッドの中で行います。

## 対象

対象は、このリポジトリのコードと、ここの Releases から配る配布物です。Doggies が起動する外部のツール（Claude Code、Codex など）そのものの脆弱性は、それぞれの提供元に報告してください。

---

To report a vulnerability, please use GitHub's private vulnerability reporting (Security tab → "Report a vulnerability"). Do not open a public issue.
