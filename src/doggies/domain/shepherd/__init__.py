"""Shepherd ドメイン: セッション状態機械、ports、events、型、プロンプト。

ここは CLI にも server にも依存しない純粋なドメイン層。
`rich` / `signal` / `sys.exit` / `display` / `ListenTUI` を import してはならない。

## post-meeting の成果物ステップをどこで実行するか（#2042）

**純変換は domain、egress は commands。**

- **純変換** = provider 非依存で、入力から成果物を作るだけのもの（`minutes` の md 書き込み、
  `pdf` の md → pdf 変換）。domain の `session.py::_run_post_meeting` で実行する。外部
  ライブラリを使う変換器そのものは `services/` に置き（`markdown_pdf` / `file_transcription`）、
  domain からは**関数内 lazy import** で呼ぶ（重い依存を domain の import 時に載せない）。
- **egress** = 外部サービスへ出ていくもの（`slack` の投稿・添付）。domain は「成果物ができた」と
  いう event を出すだけで、実際の送信は consumer 側の driver（`commands/shepherd/broadcast.py`）が
  行う。host invariant（#590）。

新しい成果物ステップを足すときはこの 1 行で判断する。判断に迷う materials（例: 外部 API を
叩いて整形する）は egress 側に倒す（domain を provider 非依存に保つ方を優先する）。

なお **domain は step の語彙を知らない**。`commands` 側のレジストリ（`_STEPS`）は gate の宣言
（ラベル・既定・候補条件・前提）であって実行層の割り当てではなく、domain は渡された集合の
membership（`"pdf" in steps`）だけを見る（#2043 / #2042 意思決定 3）。
"""
