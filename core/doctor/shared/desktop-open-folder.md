## Desktop のフォルダを開くボタン（#3184）

右のペインのプロジェクトツリーで、フォルダの行の ↗ を押すと、applog に `open_folder` が 1 行残る。
返答文の「フォルダを開く」では、フォルダの中身を開こうとした場合にこの行が残る（#3628）。
`entry` が押した場所: `project_tree`（ツリーの ↗）/ `path_link`（返答文のパス）。
パスは残さない（フォルダ名に顧客名が入りうる）。どのフォルダかは利用者に聞く。

- `outcome=opened` は OS にフォルダを開かせた（macOS は `open -a Finder` の起動まで。窓が出たかは分からない）。
- `outcome=refused` は開かずに断った。`reason`: `not_absolute`（絶対パスでない・`..` を含む）/
  `outside_project`（開いているプロジェクトの外）/ `missing`（無い。ツリーの表示が古い）/
  `not_directory`（ファイル）/ `package`（macOS の `.app` などアプリ・パッケージ）/
  `metadata_failed`（権限などで調べられない。`error` に OS の文）。
- `outcome=failed reason=open_failed` は OS の呼び出しが失敗した。`error` に OS の文。
- 押したのに 1 行も無ければ、ボタンの押下がコマンドに届いていない（古い desktop か、コマンドの許可の漏れ）。
- ファイルのパスの「フォルダを開く」とログのフォルダのボタンは別の仕組み（親のフォルダで選んで表示）で、この行は残らない。返答文で行がない場合は、欠損・対象範囲外・ファイル・macOS のパッケージも確認する。
