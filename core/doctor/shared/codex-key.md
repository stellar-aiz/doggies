### Codex の保存済み API キーを使えない
- `codex_auth_resolved` の `source` は `env`（環境変数）、`saved`（OS 保存先）、`default`（保存キーを選択せず）、`missing`（未登録）、`invalid`（空）、`error`（アクセス失敗）、`unsupported`（対応 OS 外または隔離内）を示す。保存キーは CLI の実行時に `DOGGIES_CODEX_USE_SAVED_API_KEY=1` を明示した場合のみ使う。キーの存在は有効性の検証ではない。秘密値は記録しない。
