## 共有メモリの診断（#2527 / #2530）

既存RunLogの `memory_operation` は command・project内のmemory相対path・ok・reason・intent・before_version・version・changed・stage を記録する。Claudeのmemoryツールは呼出元RunLog、Codexのmemoryツール（`doggies tool memory-mcp`）と `doggies tool memory` は `.doggies/logs/memory/` のoperation RunLogを確認し、親のtool traceと時刻で照合する。メモリ本文を診断ログに追加しない。

Codexでは、共有メモリを宣言した stage に `doggies_memory` のMCPを渡す（#3682）。書く stage だけ起動引数に `--write` が付き、MCP側のRunLogの `memory_mcp_started` の `writable` に残る。書く stage は thread を開いた後に呼出元RunLogへ `codex_memory_mcp_status`（stage・state・reason、失敗時は `tools_error`）を残し、`reason` が `ready` 以外なら起動前に止める（シェルに戻さない）。`reason` は `server_missing` / `program_not_found` / `tools_list_timeout` / `tools_missing` / `connection_failed` / `status_request_failed`。共有メモリの道具を渡す元は、宣言（`memory_access`）による共有の道具か、書き込みに犬独自の決まりがある stage（Doberman の文脈メンテ。更新案の会話では書き込みを断る）の専用MCPの `memory` のどちらか 1 つ。読むだけの stage は確かめない。

`memory_mcp_started` があるのに `tools_list_timeout` なら、道具との受け渡し（標準入出力の文字コードなど）を疑う。Windows（CP932 既定）の子プロセスは標準入力を `pin_utf8_streams` で UTF-8 に固定してから読む（#22）。

`origin=desktop` は利用者が desktop のドーベルマンタブで記憶を確かめ・直した操作（#3079）。以前の版の RunLog に残る `origin=org_roster` は、利用者が所属の名簿から選んで共有メモリへ写した操作（#3165。この経路は #3621 で取り除いた）。`origin` が無い操作は犬によるもの。desktop の操作は `doggies tool memory --origin desktop` を host で実行し、`.doggies/logs/memory/` のoperation RunLogに残る。記憶が想定外に変わった・消えたときは、まず `origin=desktop` の `command=write/delete` と時刻を確かめ、利用者の変更か犬の変更かを分けて報告する。`list` の `returned_count` は一覧に出した件数。sandbox 内からの `--origin desktop` は `reason=host_only` で拒否し、ファイルを変えない（犬が利用者の操作を装えない）。desktop が出す拒否理由は `conflict`（編集中に別の書き込みがあった）、`busy`（ロック競合）、`metadata_preservation_required`（frontmatter の既存項目の削除・変更）。

`list`/`search` は `scanned_count`・`matched_count`・`returned_count`・`returned_bytes`・`omitted_count`・`elapsed_ms`・`scan_complete`・`invalid_metadata_count` と理由別件数を記録し、`search` は `scanned_bytes` も記録する。正常なページ省略は `omitted_count` と継続カーソルで判別し、`ok=false` の読取失敗を0件と解釈しない。診断イベントには検索語・description・抜粋を記録しない。

- `memory_changed_restart_search`: 継続中に原本の集合または内容が変わった。新しい検索を先頭から始める。
- `invalid_cursor` / `invalid_limit` / `invalid_query`: 継続値・件数・検索語の形式を直す。
- `entry_too_large`: 1件が応答上限を超える。pathとメタデータを点検する。
- `metadata_preservation_required`: 本文更新で既存の未知frontmatterキーまたは壊れたheaderが失われる。元のheaderを保持して再提出する。

診断対象には `.doggies/logs/memory/` の `operation`、`migrate` RunLog も含める。

- `conflict`: 読んだ後に別の更新が入った。最新版を読み、合意した意味を保って更新し直す。
- `busy`: 他の共通メモリ操作が保存中。ロックはOSがプロセス終了時にも解放する。再読して再試行する。
- `read_only`: 読取専用のメモリ経路からの書込。stageの権限を確認する。
- `path_outside_memory` / `symlink_rejected`: 相対.mdパス違反・リンク経由の操作を拒否した。charter等はメモリ操作の対象外。
- `expected_version_required`: readで得た版が渡されていない。
- `invalid_file_type`: 通常ファイル以外、または複数hardlinkを持つファイルを拒否した。
- `file_too_large`: 1ファイル128KiBを超えた。モデルに内容の整理・分割を依頼する。
- `invalid_request` / `invalid_command`: ツール入力不正。入力スキーマを照合する。`invalid_encoding` は desktop からの要求が UTF-8 として読めないことを示す。本文や要求全文をログに出さず、送信側の文字コードを確認する。
- OS/Unicodeの例外名: 読書き権限・ファイル種別・文字コードを確認する。

`key_context_changed` は.doggies/memories配下も含むファイル差分。ツールが成功したという申告と混同しない。競合防止の保証は共通更新経路内のみで、外部エディタ・任意スクリプト・別端末の同期との排他までは保証しない。別ファイル同士の意味の矛盾はDobermanの文脈メンテで整理する。

`stage` はRunLogイベント直下、他の診断項目はpayloadに記録する。更新・削除で旧本文の復元履歴は保存しない。診断ログにも本文を転記しない。元の資料・既存の会話やtool trace・外部バックアップまで消去する機能ではない。

- `intent`: `user_update` / `expired` / `superseded` / `duplicate`。判断理由の区分で、正しさを機械が認定した値ではない。
- `invalid_intent`: 許可していない判断理由。入力スキーマを照合する。
- `stage=active`で失敗: 有効メモリの更新・削除失敗。`reason`・`before_version`・`changed`を確認し、最新版を再読して再判断する。
- `stage=complete`: 更新・削除成功。`version`は更新後の版、削除後は`missing`。

Codexの`tool_result`はコマンドの`status`と`exit_code`も確認する。`declined`は承認経路の拒否、`failed`は実行失敗で、終了コードがなくても`is_error:true`になる。出力がない場合は「provider supplied no output」と記す。SDKのコマンドitemには審査の詳細理由がないため、この値から理由を推測しない。必要時は該当sessionのCodex原ログを照合する。拒否を回避する実行や承認設定の緩和は行わない。


共有メモリの正本は `.doggies/memories/`（#2537）。`memory_operation` の `command=migrate` はhost準備CLIの移行。`state=empty/current/migrated`、`changed`、失敗段階 `inspect/lock/validate/rename`、`reason` を確認する。`migration_required` は旧配置が残っているため通常操作を拒否した状態。旧版の犬とエディタを停止し、hostで `doggies tool migrate-memory --dir <project>` を実行する。`migration_conflict` は旧新共存であり自動マージしない。`host_only` はconfined子による移行要求を拒否したことを示す。`busy` は既存projectロック競合、`symlink_rejected` / `invalid_file_type` はリンク・特殊ファイル等の拒否。OSエラーは型名と段階から調査する。rename失敗時にコピー削除へフォールバックしない。本文はログに転記しない。専用CLIのログは `.doggies/logs/memory/` のmigrate RunLog。
`command=preflight` の `migration_required` はLLM準備・操作前の旧配置検出。後続list/read/writeが拒否された場合は同じ理由の操作記録も残る。
