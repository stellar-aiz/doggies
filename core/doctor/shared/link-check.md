## リンクかどうかを調べられなかった（#3302）

リンク（symlink・Windows のジャンクション）を辿らないための検査（共有の `paths.is_link` と、それを使う各所の検査（#3563）、Doberman の容量の整理の判定）は、リンクかどうかを調べられなかった物を**リンクとして扱う**（辿らない・対象から外す・止める）。そのとき、開いている RunLog に `link_check_failed`（level `warning`）を残す。

- `payload`: `path`（project の中は project からの相対、ホームの下は `~/` からの綴り、ほかは絶対）・`error`（例外の型名）・`errno`・`winerror`。同じ実行の同じパスは 1 回だけ書き、回数は `summary.json` の `link_check_failed`（`paths` = パスの数、`checks` = 調べられなかった回数）に残る。
- 同じ実行で、そのパスは呼び出し元の理由の名前で外されている（Doberman の `link`・`linked_entry`、共有メモリと名簿の取り込みの `symlink_rejected`、plugin の写しの `symlink:<パス>`、connector の `not_a_directory`、Codex の scoped MCP の `unsafe scoped MCP auth`、provider の記録の `provider_transcript_missing`、tool relay の `relay_dir_not_trusted` など。ツリーの表示（`list-tree`）と議事録の走査は、その物を表示・列挙から外すだけで理由の名前を持たない）。それらの理由が付いた物が実際にはリンクでないときは、まずこの行を探す。
- 「無い」は調べられなかったことにならない（`FileNotFoundError`・`NotADirectoryError` はリンクではない扱いのまま。Windows は拡張長の綴りで調べるので、260 文字を超えるパスの `WinError 3` もここには出ず、本当に無いときだけ「無い」になる）。
- 読み方: `PermissionError`（`errno` 13、`winerror` 5）は親のフォルダの権限、`winerror` 21 はドライブの準備ができていない、123 は Windows で使えない名前、`errno` 63（macOS）/ 36（Linux）は名前が長すぎる、`errno` 62（macOS）/ 40（Linux）はリンクのループ。
- RunLog の外（plugin の host 道具など、RunLog を開かない実行）では、標準の logging の warning（`doggies.paths`）に同じ内容が出る。
