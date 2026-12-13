---
kind: guide
---

# CLI — プロジェクトの登録と設定の 3 層

引数は `doggies project --help` / `doggies project settings set --help` /
`doggies org --help` が正本。ここには設定を置く理由と運用上の注意を残す。
設定の宣言は `src/doggies/models/settings.py`、保存・秘匿の検査は
`src/doggies/commands/project_settings.py` を参照する。

## プロジェクトの登録

プロジェクトは `~/.doggies/config/projects.json` に登録する。
手で使う入口は 2 つ。`create` / `list` / `remove` / `favorite` / `relink` は
desktop が内部で使う。

| コマンド | 用途 |
|---|---|
| `doggies project init [DIR]` | 既存フォルダを対話でプロジェクト化。標準フォルダ作成・登録・種別と所属の指定。再実行可能 |
| `doggies project import PATH` | 標準フォルダを持つ既存案件を登録。`--ensure` は不足フォルダを作る。既存ファイルは変更しない |

`--restructure` は標準フォルダ外の資料の整理案だけを作る。
適用する項目を `--only` に並べて再実行する。全件適用のショートカットは無い。
他人の資料をモデルの判断だけで動かさないためで、適用時は LLM を呼ばない。
移動先に同名があれば移動せず報告し、資料は削除しない。

```sh
doggies project import /path/to/folder --restructure
doggies project import /path/to/folder --restructure --only 決算書.pdf
```

## 設定の 3 層と secret のルーティング（#1318）

設定は `project > org > user` の順で解決する。`--layer` を省略すると、
キーの宣言した自然な層へ保存する。秘密を同期フォルダに一律保存しないためである。

| キー | 保存先 |
|---|---|
| `myself.*` / `whisper.system_audio` / `llm.backend` | 既定は user |
| `whisper.model` | user だけ |
| `project.type` / `doberman.auto_patrol` | 既定は project |
| connector のキー | 宣言した層。org 用の項目は user にも一式で保存できる |

一般の secret を project 層へ書くには `--layer project --force` の二重明示が要る。
ただし connector が宣言した保存層の制限は `--force` でも越えられない。
未登録のフォルダで org 既定の secret を保存するとエラーにする。
案件を登録するか `--layer user` を明示し、別の workspace の token を暗黙に上書きしない。

文字起こし設定の注意:

- `whisper.model` は旧 whisper.cpp 用の日本語モデルの設定として残るが、
  現行の会議後認識は OS 内蔵の認識、無ければ Qwen3-ASR を使う。
  desktop はこの旧モデルを選ばせない。`get --json` の `in_use` が会議の言語ごとの
  実際の手段（`language`・`recognizer`・`model_name`）を示す。
  手段が無ければ `recognizer` は `null`、OS 内蔵なら `model_name` は `null`。
- `whisper.realtime_transcription` は廃止済み。`get` / `set` は未知キーとして断る。
  保存済みの値は効かず、listen / join は `settings_ignored` を記録する。
  読み取りでは設定を書き換えず、別の設定を保存したときに旧キーを除く。

## 通知（connector）

Slack 等への投稿は利用者が導入する connector が担い、本体には組み込まない。
Slack connector は本体とは別に配布され、このリポジトリには含まれない。自動導入しない。connector の repo が private なら、それを読める host の git 認証が要る。

```sh
doggies connector add github.com/<owner>/<connector の repo>@<版>
# project のフォルダで実行する
doggies connector setup slack
```

`setup` は不足分を聞き、既定で user 層へ保存した後、投稿なしの疎通確認を行う。
`--org` はその案件の所属へ保存する。org の値は user より優先する。

- 認証一式を混ぜない。org に一式のキーが 1 つでもあれば org の一式を使い、
  1 つも無ければ user の一式を使う。別の org は読まない。
- `settings set` で一式の一部だけ別層に置こうとすると停止する（`--force` で許可）。
  `setup --org` で移すときは必須項目をすべて聞く。
- 設定済みの項目は由来を示して飛ばし、`--all` で聞き直す。
  上位層の値で決まる項目は、user に保存しても効かないため聞かない。
- 非対話の `setup` は保存しない。スクリプトでは標準入力を使う。

```sh
printf '%s\n' "$TOKEN" | doggies project settings set /path/to/project connectors.slack.bot_token --value-stdin --layer user
printf '%s\n' "$TOKEN" | doggies project settings set /path/to/project connectors.slack.bot_token --value-stdin
doggies project settings set /path/to/project project.connectors.slack.channel C0123456789
```

上の token の例は順に端末の既定、案件の org 層への保存。
疎通は `doggies connector test <name> --dir <project> [--no-post]` で確認する。
旧 `slack_bot_token`（`env.SLACK_BOT_USER_OAUTH_TOKEN`）と
`project.slack.channel.id` は connector が読むので入れ直さなくてよい。
token は org の新キー、旧キー（project・org）、user の新キー、旧キー（user）の順。
旧設定があるのに connector が無ければ、Shepherd が導入コマンドを案内する。

## チャットの会話の取り込み（connector）

会話の取り込み（能力 `conversations`）に対応した connector なら、設定した宛先の会話を案件に取り込める。

```sh
# project のフォルダで実行する
doggies connector fetch slack
```

- 1 回で、前回取り込んだ時点から今までに増えた会話を取る。初回と、古いスレッドをどこまで見直すかは connector が決める。
- 置き場所は案件の `.doggies/connector/<name>/fetched/<時刻>/threads.jsonl`。1 行が 1 スレッドで、
  増えた物があったスレッドを、親と返信を含めて丸ごと入れる。形は `core/schema/connector_thread.schema.json`。
- 失敗したときは、次の実行で同じところから取り直す。
  connector の設定（token などの秘密の項目を除く）か org を変えると、初回として取り直す。初回は直近の分だけなので、
  間が空いていると、その間の会話は入らない。

取り込んだ会話は、Shepherd が 1 日 1 つの議事録にまとめる。

```sh
doggies shepherd chat-minutes
```

- `--fetch` を付けると、先に会話の取り込みも行う。会話を取り込める connector が複数あれば、全部から取り込む。
- 置き場所は `1_Communication/Minutes/YYYYMMDD_チャット.md`。話題ごとに決定・依頼・未決を書く。
- まだ議事録の無い日と、発言が変わった日だけを作る。**作り直すと、書き足した内容は消える。** 改名や移動はそのままでよい。
- 以前のスレッドに返信が付いたら、返信の日の議事録にそれまでの経緯も書く。以前の日の議事録は変えない。
- 決定も依頼も無い日は作らない。

## メンションの受け取り（connector）

メンションの受け取り（能力 `mentions`）に対応した connector なら、チャットで doggies にメンションした内容を、スレッドの流れごと案件に受け取れる。

```sh
# 自分のチャットの ID を、token と同じ層に入れる（token が org 層なら --layer user を外す）
doggies project settings set /path/to/project connectors.slack.user_id U0123456789 --layer user
# project のフォルダで実行する
doggies connector mentions slack
```

- 受け取るのは**自分のメンションだけ**。ほかの人のメンションは数だけを記録する。ID が未設定なら何もしない。
- 1 回で、前回から今までに増えた分を受け取る。24 時間より前のものは受け取らない。
- 置き場所は案件の `.doggies/connector/<name>/mentions/`。案件フォルダを共有していても、利用者ごとに分かれる。
- 会話の取り込みとは別に続きを覚えるので、どちらを先に実行してもよい。

受け取ったメンションに、Husky が案件の資料から答えの下書きを作る。**チャットには何も送らない。**

```sh
doggies husky answer-mentions /path/to/project
```

- まだ応えていない自分のメンションに、古い順に 1 回 5 件まで答える。失敗したら次の実行でもう一度試し、2 回で打ち切る。
- 下書きは、受け取ったメンションの隣の `answers/` に置く。何を聞かれたとみなしたか（`question`）、答え（`answer`）、読んだ資料（`sources`）が入る。
- Husky が使えるのは、案件の資料を読む専用の道具だけ。書き込み・シェル・Web は使えない。
- 名前に `stakeholder` を含むファイル、`0_KeyContext/` の `history.md` とその写し、共有メモリ、実行ログは読ませない。答えはチャットの全員が読むため。
- URL、端末のパス、鍵のような文字列、全員への呼びかけが入った答えは、下書きにしない。
- `--receive` を付けると、受け取りと答えを 1 回で行う。新しいメンションが無かった回は、実行ログを残さない。

下書きを確かめて、スレッドに送る。**チャンネルの全員に見える。**

```sh
doggies husky mentions /path/to/project --json
echo "15 日です。" | doggies husky reply-mention /path/to/project <id> --connector slack --sha256 <sha256>
```

- `<id>` と `<sha256>` は一覧に出る。送るのは標準入力の文そのもので、下書きのファイルは読み直さない。下書きと同じ検査に外れた文は送らない。
- 同じメンションには 1 回だけ送る。送れたか分からないときは `unconfirmed` になり、自動では送り直さない。チャットで確かめて、届いていれば `--action delivered`、届いていなければ `--action resend` を付ける。
- 送らないなら `--action discard` で捨てる。
- `--json` を付けたときの標準入力は `{"text": "送る文"}` の 1 行。

Desktop は、起動してから一度でも開いた案件について、開いている間 1 分ごとに受け取りと下書き作りを行う。Husky のタブに
下書きが並び、確かめて「スレッドに送る」を押すまで投稿しない。見回りは Husky の最初の画面で案件ごとに止められる。
つながらない失敗が続く間は間隔を延ばし（最長 15 分）、設定が足りないときは直すまで見に行かない。

## org 層

org は**利用者の所属**であり、クライアントではない。クライアント情報は案件内に置く。
同じ所属の設定は `~/.doggies/config/orgs/<org_id>/settings.json` で共有する。
設定は `settings set --layer org` で作られ、専用の作成・削除コマンドは無い。
旧 `members.json` は読みも削除もしない。

- org 未指定の案件は `_default` に属する。登録上の `org_id` は空文字のままで移行不要。
  org を明示した案件は `_default` を継承せず、自分の org と user だけを読む。
- `_` 始まりの id は予約され、例外は既定の所属を指定する `_default` だけ。
  パス区切り・`.`・`..` も id に使えない。
- 再 import 時に `--org-id` を省略しても登録済みの所属は変わらない。
  既定へ戻すときは `--org-id _default` を明示する。

id は紐付けの不変なキーで、CLI で org を指定するときは id を使う。
表示名だけを `doggies org set-name <id> <名前>` で変えられ、空文字で消せる。
表示名は `org.json` に保存し、設定・登録・フォルダ名は変えない。
`project list --json` の `org_name` は未設定なら `null`。
`org list` / `org show` は表示名が無ければ id、既定の所属なら「既定の所属」を表示する。

`org list` / `org show` は読み取り専用の点検にも使える。
「宣言のみ」は所属を指定したが設定が無い状態、「孤児」は保存先だけあって所属案件が無い状態。
既定の所属にはこの警告を出さない。

同期フォルダの長いパスに別名を付ける場合は、例えば次のようにする。
引用符内の `~` は展開されないので `$HOME` を使う。

```sh
ln -s "$HOME/Library/CloudStorage/OneDrive-SharedLibraries-.../Documents/" ~/stellar/aiz
```

## 名簿（自社とパートナーの人物）

名簿は、利用者が同期フォルダ（OneDrive など）に置く Markdown で、チームで共有する。
doggies は名簿のフォルダを読むだけで、書かず、場所を覚えず、所属（org）とも結び付けない。
クライアントの情報は書かない（クライアント側の関係者は案件の `0_KeyContext/stakeholders.md`）。

```text
portal/                 # 名前は自由
└─ people/              # これを渡す（名前は自由）
   ├─ members.md        # 自社
   └─ partners/
      ├─ サンプルコンサルティング.md
      └─ subcontracts.md   # 1 社とは限らない。区分でまとめてもよい
```

1 ファイルが 1 つの束で、1 人は `##` 見出し 1 つとその下の本文。項目は自由に書く。
最初の `##` より前は束の概要で、その束から 1 人でも選べば一緒に取り込まれる。
`##` を人以外の区切り（「会社の概要」「部門」など）に使うと、それも 1 人として選択肢に並ぶ。
名簿に `<!-- -->`（表示されないメモ）は使わない。その中に書いた `##` の行も 1 人として読まれる。

```markdown
# サンプルコンサルティング

製造業の案件で協業する会社。案件では「サンプル」と呼ぶ。

## 佐藤 花子

パートナー。製造業を担当。

## 鈴木 一郎

プリンシパル。調達改革に詳しい。
```

`##` が 1 つも無いファイルは、ファイル全体が 1 つの選択肢になる。
束の名前（ファイル名）に区切り・先頭の `_` / `.`・`:` は使えず、1 ファイルの上限は 128 KiB。

### 案件への取り込み

```sh
doggies roster import /path/to/portal/people --dir /path/to/project --dry-run
doggies roster import /path/to/portal/people --dir /path/to/project
doggies roster import /path/to/portal/people --dir /path/to/project \
  --only members --only "partners/サンプルコンサルティング:佐藤 花子" --yes
```

選んだ人から、案件の `0_KeyContext/team.md` の全文を作る。対象は登録済みの案件の根だけ（`--dir` の既定はカレント）。
犬（Husky・Shepherd・Doberman）は `team.md` を `charter.md`・`stakeholders.md` と同じく会話の最初に受け取る
（Husky は新しい会話の初回だけ。進行中の会話には届かない）。

| 指定 | 意味 |
|---|---|
| `--only <束>` / `--only <束>:<見出し>` | 取り込む束（`members` / `partners/<名前>`）か、その中の 1 人。繰り返し可。束だけならその時点の全員 |
| `--only` なし | `team.md` があれば前回と同じ人、無ければ読める束の全員 |
| `--dry-run` | 書かずに、束と人の一覧・今回の選択・今の `team.md` と同じか違うかを返す |
| `--yes` | 今の `team.md` と内容が違うときに置き換える |

| 結果（`--json` の `result`） | 意味 | 終了コード |
|---|---|---|
| `created` | `team.md` が無かったので作った | 0 |
| `unchanged` | 同じだったので何もしていない | 0 |
| `replaced` | 違っていて、`--yes` で丸ごと置き換えた | 0 |
| `dry_run` | 書いていない。`state` が `absent` / `same` / `differs` | 0 |
| `not_replaced` | 違うが `--yes` が無いので置き換えていない | 1 |
| `failed` | `reason` を見る。何も書いていない | 1 |

- `team.md` は取り込みの持ち物で、置き換えは丸ごと。案件側で直した内容は消える。案件に固有の役割は `charter.md` に書く。
- 同期はしない。名簿を直しただけでは案件は変わらず、取り込み直したときだけ変わる。
- 前回選んだ人は `team.md` の先頭（frontmatter の `roster:`）に記録し、そこから読み戻す。本文の見出しは読み戻しに使わない。
  名簿に人が増えても自動では入らない。
  前回選んだ人の見出しを名簿で直す・消すと `missing` に出て、置き換えると `team.md` からも消える。
- 同じ束に同じ見出しが 2 つあると、その束は読めない扱い（`duplicate_heading`）になる。開けないファイルも、その束だけ読めない扱いになる。
  前回取り込んだ束がいま読めないときは、置き換えずに失敗する（`selected_bundle_unreadable`。名簿を直せば元の選択のまま戻る）。
- `##` 見出しの無い束を束ごと取り込んだ後で、名簿に `##` 見出しを足しても、その人たちは自動では入らない（選び直す）。
- `team.md` の上限は 64 KiB（`team_too_large`）。

以前の版で `~/.doggies/config/orgs/<org_id>/` に書いた名簿（`members.md` / `partners/`）は読まなくなった。
同期フォルダへ手で移す。案件の `.doggies/memories/` に取り込んだ `members.md` / `partners/*.md` は残るので、
`team.md` を作ったら手で消す（残すと、犬が共有メモリの検索で古い名簿を拾う）。

## Codex の保存済み API キー

Desktop に保存した OpenAI API Key を CLI から使うときだけ
`DOGGIES_CODEX_USE_SAVED_API_KEY=1` を指定する。
ChatGPT の契約とは別の API 従量課金になる。未指定なら保存値を読まない。
既存の `OPENAI_API_KEY` が優先し、保存キーが無い・読めない場合はエラーにして
通常ログインへ自動で切り替えない。

macOS は `DOGGIES_CODEX_USE_SAVED_API_KEY=1 doggies ...`。
PowerShell は `$env:DOGGIES_CODEX_USE_SAVED_API_KEY = '1'` を実行前に設定し、
実行後に `Remove-Item Env:DOGGIES_CODEX_USE_SAVED_API_KEY` で解除する。
