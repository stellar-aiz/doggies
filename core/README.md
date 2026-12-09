# doggies core

各犬の**人格**を司る宣言的資産の置き場。persona（`dogs/`）・スキル（`skills/`）・出力契約（`schema/`）を .md / JSON で定義し、実行コードは持たない。消費側の実装は `src/doggies/assets.py`。

| 資産    | 役割                                                       | 配置先                       | agents や python からの参照方法 |
|:------:|:-----------------------------------------------------------|:-----------------------------|:------------------------------|
| dogs   | 各犬の stage 定義 (`{dog}/{stage}.md`)。frontmatter は Stage 設定、body は persona | ディスクに書かない                | `load_stage_manifest` が本プロセス内で read |
| schema | 各犬のアウトプット形式を規定し、各犬の連携を担保するために使われる     | ディスクに書かない（validation 専用 + structured output で backend へ渡す）| `SCHEMA_DIR`（Python ランタイム専用）|
| skills | 各犬の独自のスキルを定義し、各犬の振る舞いを規定するために使われる     | user scope `~/.claude/skills/`（Codex は `~/.agents/skills/`）へ常駐 install。content-hash manifest で冪等更新（#757） | `/skill-name`                  |
| object_types.yaml | 同梱の型の定義。議事録・作業・データ・ルーチンの 4 つの型の表示名と Property（名前・表示名・値の形・上限）を書く（Issue #89） | ディスクに書かない | `domain/common/object_types.py` の `bundled_object_types` が本プロセス内で read（`OBJECT_TYPES_PATH`） |
| doctor | 診断の手引き。共有の索引は `common.md`、本文は `shared/` と `shepherd/` に持ち主別に置く（#3725） | ディスクに書かない | `doggies doctor shepherd` は索引を渡し、LLM は該当する本文を読む（`DOCTOR_DIR`） |

`dogs/` は注入されない: `load_stage_manifest` が `core/dogs/{dog}/{stage}.md` を 1 回 read し、
frontmatter を `StageSpec` の Stage 設定に、body を `StageSpec.system_prompt` 文字列に変換して
backend へ渡す。persona は in-memory で運ばれ、ディスクには書かれない（#467）。

`schema/` も注入されない（#751）: schema はプロジェクトディレクトリにも stage .md body にも書かない。
structured output を使う stage だけ、`StageContext.output_schema()` が返した schema を backend が provider の
仕組み（Claude の `output_format` / Codex の `output_schema`）で渡す。body に `{{schema:<name>}}` を書くと
`load_stage_manifest` が `ManifestError` で止める（#2260）。
新しい schema は `*.schema.json` の名前に揃える（既存のファイルは改名せず、新規から揃える）。

`skills/` は project scope（`{project}/.claude/skills/`）へは書かない（OneDrive 同期による組織漏洩・
git working tree 汚染の回避、#757）: `install_user_skills` が起動時に user scope へ冪等 install する。
skill 間の参照は **self-relative（`../{skill}/SKILL.md`）か skill 名**で書く。user scope に flatten されると `{project}/.claude/skills/...` の project-root 相対参照は壊れる。
