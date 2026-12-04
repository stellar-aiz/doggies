# behavior — 製品の振る舞いを実機で確かめる試験

録音・文字起こしなどが実機で動くかを、人の操作なしで確かめる。何を確かめるか、何が成り立てば合格かは、
`.feature`（Gherkin）に書く。どの OS でも同じ scenario は `behavior/features/`、OS で確かめることが違う
scenario は `behavior/<os>/features/` に置く。実行には pytest と pytest-bdd を使う（#3449）。

`uv run pytest behavior/<os>` は、共通の scenario とその OS だけの scenario の両方を流す。共通の scenario の
うち OS で中身が違う step（音声の合成など）は、OS ごとの step 定義（`behavior/<os>/steps/`）が受け持つ。

既定の `uv run pytest` と pre-push は `tests/` だけを流すので、ここの試験は流れない。フォルダとタグを
指定したときだけ流れる。部品の単体試験は `tests/behavior/` にあり、こちらは既定の pytest で流れる。

## 流し方

```
uv run pytest behavior/macos -m smoke -n0              # タグ @smoke の scenario をまとめて
uv run pytest behavior/macos -m file_transcription -n0 # scenario を 1 つだけ
uv run pytest behavior/macos -m smoke -n0 --behavior-out <dir>  # 結果フォルダの置き場を指定する
```

- `-n0`（直列）が要る。付けないと scenario を実行せずに止まる（再生デバイスなど PC に 1 つしかないものを使うため）
- 何を流せるかは `--collect-only -q` で一覧にできる。このときは結果フォルダを作らない
- OS ごとの前提と scenario は `behavior/<os>/README.md`

## 結果

1 回の実行ごとに、結果フォルダ（既定は一時フォルダの `doggies-behavior/` の下）を作る。

- `result.json`: scenario ごとの状態・理由・時間・詳細（`detail`）。scenario が 1 つ終わるたびに書き直すので、
  途中で落ちても終わった分が残る。実行した commit・未 commit の変更の有無・OS・設定（秘密と `myself.*` は
  名前だけ）・文字起こしの手段も残す。同じ PC・同じ指定の前回の結果と比べた数値の変化を
  `compared_with_previous` に残す（合否には使わない）
- `work/<試験のファイル>/<scenario>/`: scenario の作業ファイル（合成した WAV など）。`result.json` の
  `scenarios` の鍵も同じ nodeid（`behavior/macos/test_features.py::test_…`）

## 状態と終了コード

| 状態 | 意味 | step での書き方 |
|---|---|---|
| `pass` | 合格 | — |
| `fail` | 判定が不合格 | Then の `assert` |
| `error` | 例外・時間切れ（判定まで進めなかった） | 時間がかかる操作には制限時間を付ける |
| `not_run` | 前提が足りず流さなかった | `pytest.skip("理由")` |
| `unmeasurable` | 流したが判定できなかった | `raise Unmeasurable("理由")`（`behavior.plugin.status`） |

終了コードは 0 = すべて `pass`、1 = `fail` か `error` がある、2 = それ以外（`not_run` か `unmeasurable` がある、
または `pass` が 1 つも無い）。前提が足りずに流さなかった回を合格にしない。

pytest 自身の中断（Ctrl-C）や集めるときのエラーも終了コードが 2 になる。この場合 `result.json` の
`finished_at` と `exit_code` は空のままで、`pytest_exitstatus` に pytest の終了コードが入る。

## 試験を足すとき

1. 何の故障を検出したいか、既存の試験や `tests/` の単体試験で足りない理由を決める
2. scenario を書く。どの OS でも同じ文で書けるなら `behavior/features/`、その OS でしか意味が無いなら
   `behavior/<os>/features/` に置く。前提（Given）・操作（When）・合格の基準（Then）を文で書き、
   閾値は数値のまま文に入れる。scenario には、まとまりのタグ（`@smoke` など）と、1 つだけ選ぶための英語のタグを付ける
3. 新しい言い回しの文を書いたときだけ、step 定義を足す。中身が OS に依らないものは `steps/`、OS で違うものは
   `<os>/steps/` に置き（共通の文なら OS ごとに 1 つずつ）、`<os>/conftest.py` で読み込む。前提が足りないときは
   `pytest.skip` に理由を書く
4. 製品を動かす処理は `support/drivers.py`（OS に依らないもの）か `<os>/support/`、計測は `support/measures.py` に置き、
   `tests/behavior/` に単体試験を書く。製品のコード経路をそのまま呼び、試験の側に書き直さない
5. 実機で流し、`result.json` の要約（終了時に表示される 1 行）を PR に付ける

## 置き場

```
behavior/
├── conftest.py      並列の拒否、結果の出力（中身は plugin/hooks.py）
├── features/        どの OS でも同じ scenario
├── plugin/          runner と reporter の拡張（status: 状態と終了コード、report: result.json）
├── support/         OS に依らない部品（measures: 計測、drivers: 製品を動かす、webdriver: desktop の画面の操作）
├── steps/           OS に依らない step 定義
└── macos/           macOS で流す試験（test_features.py、steps/、support/。macOS だけの scenario は features/ に置く）
```
