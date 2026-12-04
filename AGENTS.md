# Doggies 開発ガイド

戦略コンサルタント向けマルチエージェント AI フレームワーク。概要と開発手順は [README.md](README.md)。**設計の正典は下の憲章 5 原則で、`docs/` の文書はすべてその適用記録である**（規約は [`docs/README.md`](docs/README.md)）。細部は各モジュールの docstring を正本とする。

## 憲章 — 5 原則

設計判断はこの 5 つから導く。

### 1. confinement — LLM は自 project の外に到達しない

1 台に複数クライアントの機密を置くコンサルタントの道具であり、読みの隔離が製品価値。

- 子に与えるのは project(rw) + 承認した bind(rw) + skills(ro) + doggies 自身のランタイム(ro+exec) + session tmp(rw) だけ。read は deny-default の allowlist、env も allowlist（LLM 認証だけを接続先に応じて渡し、Slack / GitHub / AWS 等の業務資格情報は渡さない）。sandbox の適用に失敗したら実行しない
- bind は project 設定（`plugins.<name>.bind`）の提案を利用者が host で承認したものだけ（`~/.doggies/config/binds.json`、`~/.doggies/repos/` 配下に限る）。LLM が設定を書いても増えるのは提案だけで、檻は広がらない。複数 project で共有されうる
- 子が読むファイルを増やしたら、同じ PR で `assets.own_asset_roots()` に足す。宣言は「子が実際に読むもの」から出発する
- project を対象に起動した犬は自 project しか読み書きしない（メモリも同じ）

#### Windows で受容する保証範囲

Windows は `windows-tool-gate` を既定とし、上記の OS による読み取り隔離と
sandbox 適用の要件に対する例外として運用する。
許可資源と環境変数の allowlist、自 project だけを扱う方針は維持するが、
全ファイルアクセスを OS で強制的に制限する保証は持たない。

- Claude の直接ファイルツールは hook で許可範囲を検査する。
  シェルと任意コード実行のファイルアクセスは tool-gate では隔離しない。
- Codex には Claude と同じ hook 接続がない。Provider 自身の制御と
  Doggies の tool-gate を区別し、両 Provider で同一の読み取り隔離を保証しない。
- 実効方式は `tool-layer` として観測する。`os-kernel` と表示したり、
  全経路で読み取り隔離を満たしたと扱ったりしない。
  未知・廃止済みの方式の指定を tool-gate に黙って読み替えず、起動前に拒否する。

この例外は Windows の既定運用に限る。macOS / Linux の OS 隔離要件は維持する。
判断の理由と経緯は
[Windows tool-gate 既定化 ADR](docs/history/20261118_windows-tool-gate-default.md) に記録する。

### 2. provider 非依存 — LLM・音声・チャット・OS を特定サービスに依存させない

interface（port）で切り、実装は `services/{provider}` に閉じる。

- domain は host も provider も知らない。依存方向は `commands/` → `domain/` → `services/`・`models/`
- 犬の仕事のやり方は `core/` の宣言（stage .md の frontmatter と body、skills）が正本で、特定 CLI の agent 機構に依存しない。stage は 1 file = 1 stage、LLM モデルは frontmatter `models.{claude,codex}` が唯一の正本、persona はディスクへ注入せず in-memory で渡す
- 犬同士は project ディレクトリのファイルだけで結合し、`commands/{dog}` 間の import は 0 件。犬固有の transport port は作らない

### 3. minimum deps / minimum license — 配布先の制約の中で動く

配布先はクライアント企業の管理 PC。admin 権限も追加インストールも太い回線も前提にできず、ライセンス義務を増やさない。

- 常駐プロセスも外部インフラも持たない。driving host は commands（CLI と desktop の subprocess spawn）のみ。ユーザーが起動し終了条件を持つ長寿命 foreground は可
- 依存は 同定 / 解決 / 調達 / 配送 / 利用可能化 の 5 層で扱い、`is_ready()` が唯一の契約。どうやって揃ったかを doggies は問わない
- 利用者に渡すファイル（OOXML を含む）を生成・検証するスクリプトは、同梱済みの依存だけで動く場合に限って持つ。外部のアプリケーションを前提にせず、マクロを含むファイルは作らない。同梱物は SBOM で数え、copyleft を増やさない

### 4. 決定論と積極的制約 — LLM に任せる範囲を最小にし、任せる部分には制約を張る

- LLM は値・意図・判断だけを書く。描画・検証・統合・投稿は機械が決定論で行い、不変則が破れたら成果物を出さない。冪等で、既存を上書きしない
- 例外として Husky の `consulting-slides` は、LLM が同梱部品を使うコード（`slide_kit` でのラフと本番の描画、`pptx_edit` での外部PPTXの編集）を書いてよい。機械ゲートとして lint の ERROR 0、ラフと本番の数字・見出しの照合、全ページ画像の生成、既存ファイルを上書きしないことを残す。他の憲章原則は適用する
- 例外として Husky の `data-to-chart` は、依頼ごとにチャート描画用 Python スクリプトを生成できる。スクリプトを対象の作業の版に保存し、同梱の実行環境で実行する。入力と既存成果物を上書きせず、画像と根拠を残す。他の憲章原則は適用する。
- LLM に渡す部分は schema・許可ツール・停止分類・型枠で構造的に縛る。穴の数は固定し、「N 個目が欲しくなったら設計を疑う」

### 5. observability — ログは出し惜しみしない

仮に問題が起きた場合に **`doctor` がログを読むだけで原因を特定できること** が全機能の完成条件。

- いつでも、できる限りの情報をログに出す。出さない理由は秘密・個人情報・サイズだけ
- 失敗を `unknown` に丸めない。判断と分岐・正常時の状態・相手（外部）の状態も残す。隔離やゲートで落としたものは「落とした」ことを残す（値ではなく名前）
- 1 コマンド実行 = 1 RunLog ディレクトリ。ファイルは常時フルで、verbose は表示だけを切り替える。既存の形式（RunLog・session 成果物・journal・wire・desktop applog）を使い、新形式は最後の手段。語彙を足したら、その語彙の持ち主の診断を同じ PR で更新する。犬の語彙はその犬の診断（`doggies doctor {dog}`。Shepherd の手引きは `core/doctor/shepherd/`）に、どの犬のものでもない語彙は共有の診断の手引き（`core/doctor/common.md` が索引、`core/doctor/shared/` が本文）に足し、ほかの犬の診断や手引きには書かない

## 作業原則

- ユーザーが実装を依頼するまで、勝手に実装を始めない
- 設計と変更は、次の 3 つに順番に答えてから始める。前の問いに答えられないうちは、次へ進まない
  1. **解きたい課題は何か** — 誰が何に困っていて、何ができれば解決かを 1 文で言える。変更が実際にそれを解いている
  2. **概念設計は何か、既存と整合しているか** — 何を、どこに置き、誰のものか。既存の概念・ファイル・仕組みのどれに当たるかを先に確かめ、新設するなら既存では足りない理由を示す。憲章 5 原則に反しない
  3. **課題に対して最小で、素直か** — 新規ファイル・抽象・依存・状態は、現在の要件に必要な場合だけ追加する。小ささと evolvability がぶつかるときは、後から変えやすい素直な形を選ぶ

## 犬ごとのスコープ分離（開発体制）

各犬は独立した担当領域である。依頼は原則として一匹に閉じる。

- `commands/{dog}/`、`domain/{dog}/`、`services/{dog}*.py`、`core/skills/{dog}/`、`core/dogs/{dog}/` は担当犬の範囲で編集する。
- 他の犬に同じ問題を見つけても勝手に直さず、Issue 化するか指示を仰ぐ。
- `domain/common/` や犬名を持たない共有 service の変更は、着手前に同意を得る。
- 犬固有の設計原則は、存在する `src/doggies/domain/{dog}/__init__.py` と配下 README を正本とする。domain を持たない犬は `commands/{dog}/` の docstring と `core/dogs/{dog}/` の宣言を参照し、正本のためだけに domain を新設しない。

## 個別契約

- desktop の層責務は `desktop/src/architecture-contract.test.ts` が正本である。
- desktop UI の UAT はスクリーンショットを証跡として残す。実機の制約は `docs/history/20260729_desktop-ui-uat-evidence.md`。

## ブランチ・レビュー・マージ

- `main` に直接コミットせず、`feat/`、`fix/`、`refactor/` などの prefix を持つブランチから PR を作る。
- PR は GitHub の **Create a merge commit** でマージする。squash / rebase merge は標準運用にしない。
- 長い Issue / PR 本文は `scripts/gh_body.sh <番号> <本文ファイル>` で送る。送信後に本文を取得し直してバイト単位で照合するので、黙って切れたまま気付かないことが無い。
- リリース手順は README の [「リリース」](README.md#リリース)節を参照する。
