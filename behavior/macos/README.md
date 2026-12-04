# behavior/macos — macOS の振る舞いの試験

```
uv run pytest behavior/macos -m smoke -n0
```

| タグ | scenario | 音 | LLM |
|---|---|---|---|
| `@synthesize_speech` | 日本語の台本から音声ファイルを合成できる | 鳴らない | 呼ばない |
| `@file_transcription` | 合成した音声を、会議後の文字起こしと同じ手段で文字にできる | 鳴らない | 呼ばない |

どちらもどの OS でも同じ scenario で、`behavior/features/smoke.feature` にある（`@smoke` に入る）。台本・キーワード・
閾値はそこを読む。

## desktop の画面（`@desktop`）

```
uv run pytest behavior/macos -m desktop -n0
```

| タグ | scenario |
|---|---|
| `@desktop_project_list` | 試験用の HOME に登録したプロジェクトの名前が一覧に出る |
| `@desktop_select_project` | プロジェクトを選ぶと、見出しと一覧の選択がそのプロジェクトに変わる |

scenario は `behavior/macos/features/desktop.feature` にある。音は鳴らず、LLM も呼ばない。

- desktop の開発用ビルドを `npm run tauri -- dev --features webdriver` で起動する（初回は desktop のコンパイルで数分かかる）。
  feature `webdriver` は、埋め込みの WebDriver の窓口（`tauri-plugin-wdio-webdriver`）を入れる。配布版には入らない
- dev server の port と試験用の HOME は env provisioner（`scripts/env-provision provision <checkout のフォルダ名>`）が払い出す。
  画面は試験用の HOME のプロジェクトだけを出す。試験用の HOME が確かめられなければ desktop を起動せず `not_run` にする
- 画面の操作は窓口が画面の中で行う。OS から合成のクリックやキー入力は送らないので、前面の別アプリに入力が漏れない
- 起動の出力は結果フォルダの `desktop.log`、scenario ごとの画面は `work/<scenario>/screen.png` に残る
- npm・cargo・`desktop/node_modules`・desktop に同梱する doggies core のどれかが無ければ、案内を理由に `not_run`

## 前提（音声）

- 音声の合成に `say` の日本語の声を使う（`Kyoko` が無ければ最初の日本語の声）。日本語の声が無ければ `not_run`
- 文字起こしは製品の会議後の文字起こしと同じ手段（`doggies-speech`、無ければ transcribe.cpp の Qwen3-ASR）を使う。
  そろっていなければ、取得の案内を理由に `not_run`

状態・終了コード・結果フォルダ・試験の足し方は [`behavior/README.md`](../README.md)。
