## Codex の Web 調査

RunLog の `WebSearch.input.queries` は実行した検索語。`WebOpen` は SDK が通知したページ操作で、
本文の取得成否は不明。Husky の `doggies_research/fetch_page` が本文を返した場合は、同じ
`tool_use_id` の `WebFetch` と `tool_result` に URL と HTTP ステータスが残る（#3472）。
この経路は公開 IPv4 アドレスへの HTTPS（443 番）で受けたテキスト本文を最大 32 KiB 返す。
起動時の `codex_research_mcp_status` の `state=connected` と `available=true` は、同じ thread から
取得ツールを列挙できたことを示す。接続に失敗した場合は `tools_error` を確認する。
リダイレクトは最終 URL を指定して再取得する。プロキシ必須の接続、PDF などのバイナリ、
空本文は取得成功に含まれない。
