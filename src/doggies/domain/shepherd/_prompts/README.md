# `_prompts/` — shepherd 用プロンプトテンプレート

このディレクトリは、shepherd が LLM backend に投げる **user prompt** の本文を
`.md` テンプレートとして外出しした置き場である。Python の `prompts.py` は
`importlib.resources` 経由で各テンプレートを読み込み、`str.format` で値を
埋め込んで返す loader として動作する。

`_` prefix は「外部から `import doggies.domain.shepherd._prompts` 経由で
直接アクセスせず、`prompts.py` の loader 関数を経由してのみ読む internal
asset」の意図を示す Python 慣習。

## 配置の原則

- 1 stage = 1 サブディレクトリ。`pre-meeting/` / `backyard-chat/` / `post-meeting/` /
  `meeting-diagram/` / `chat-minutes/` の 5 種類で、shepherd の 5 stage に対応する（会議中の助言の
  `in-meeting/` は #3185 で無くなり、そこにあったチャットの 2 枚は `backyard-chat/` へ移した）
- 各サブディレクトリは `base.md` を持つ。同じ stage に別用途のテンプレートが
  あれば並列に置く（例: `post-meeting/repair.md`）。どのテンプレートをどの関数が
  読むかは末尾「関数名と path の対応」を参照

## テンプレートの記法

テンプレートは Python の `str.format` で値を埋め込む。利用可能な placeholder
は phase ごとに異なる：

| stage | placeholder |
|---|---|
| `backyard-chat/chat.md` | `{question}` |
| `pre-meeting/base.md` | （なし） |
| `post-meeting/base.md` | `{full_transcript}` |
| `post-meeting/repair.md` | （なし） |
| `meeting-diagram/base.md` | `{minutes}` / `{minutes_name}` |
| `chat-minutes/base.md` | `{date}` / `{conversation}` / `{charter_context}` / `{existing_topics}` / `{topics_max}` / `{topics_max_chars}` |
| `chat-minutes/repair.md` | `{reason}` / `{nothing}` |

### `{` リテラルの escape

`str.format` の規則上、テンプレート内で `{` `}` をリテラルとして出したい場合は
`{{` `}}` に escape する必要がある。特に以下のような文字列を埋める際は注意：

- pseudo placeholder（LLM backend に対する指示として `{cwd}` 等の名前を見せたい場合）
- JSON 例（`{"id": "T-001"}` 等）
- 他

escape 漏れがあると `KeyError` で実行時に死ぬ。新規テンプレート追加時は
`prompts.py` の関数を実行して戻り値を確認すること。

### 末尾改行

`.md` ファイルは末尾に改行を持つ慣習だが、loader 側で `rstrip("\n")` するため
ファイル末尾に改行があってもなくても挙動は同じ。テキストエディタの慣習に従って
末尾改行付きで保存して構わない。

## なぜ `core/` に置かないのか

`core/agents/`、`core/skills/`、`core/schema/` は `~/.claude/` 配下や
`{project}/.claude/` 配下に **inject される asset** 専用である（`assets.py`
参照）。本テンプレートは inject されず Python が直接 read するため、
`core/` の意味論を侵さないよう `src/doggies/domain/shepherd/` 配下に
package data として併置する。Issue #202 / #353 の議論を参照。

## 関数名と path の対応

| Python 関数 | 読み込むテンプレート |
|---|---|
| `prompts.chat_prompt(question)` | `backyard-chat/chat.md` |
| `prompts.pre_meeting_prompt()` | `pre-meeting/base.md` |
| `prompts.post_meeting_minutes_prompt(full_transcript)` | `post-meeting/base.md` |
| `prompts.post_meeting_minutes_repair_prompt()` | `post-meeting/repair.md` |
| `prompts.meeting_diagram_prompt(minutes, minutes_name)` | `meeting-diagram/base.md` |
| `prompts.chat_minutes_prompt(...)` | `chat-minutes/base.md` |
| `prompts.chat_minutes_repair_prompt(reason, nothing)` | `chat-minutes/repair.md` |
