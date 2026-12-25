# Pydoll 3.0.1 による模擬会議（#475）

**Chrome 159 で補完後の共通試験は 16 件成功。Edge の選択は失敗。**
`channel="msedge"` だけでは Chrome が起動した。実行ファイルを指定する方式を
共通試験に使った。Edge 本体の明示起動、Windows での動作は未実施。

## 再現

作業ツリーのルートで、Python 3.12 と通常版の検証用ブラウザを使う。
下記は macOS での例。Edge があれば `JOIN475_EDGE` にその実行ファイルを設定し、
共通試験も Edge で行う場合は `JOIN475_BROWSER` に同じパスを指定する。
各試験が専用プロセスと一時プロファイルを作る。既存の会議やアカウントは使わない。

```sh
d=tests/experiments/join470
out=$(mktemp -d)
uv venv --python 3.12 "$out/env"
. "$out/env/bin/activate"
uv pip install -r "$d/pydoll/requirements.txt"
uv pip check
export PYTHONPATH="src:$d"
export JOIN475_BROWSER="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
python -m compileall -q "$d/pydoll"
python "$d/pydoll/test_adapter.py"
python "$d/run.py" --candidate pydoll --out "$out/pydoll"
```

基点は `add1719`。共通ファイルの最終変更は `1599427`。
候補コミットは実行した版の `result.json` の `commit`、共通版は `baseline`。
比較時には `fixture_sha256` も照合する。生のログ、出力先の内容は共有しない。

## 再利用と補完

- 現行の模擬セッション、入室判定、音声フック、非同期受理、退出前回収、
  診断を基準アダプターごと再利用した。Teams 内の例外型の読み込みと
  ブラウザ起動関数を逐次実行中だけ置換する。同一プロセスでの並列利用は不可。
- `locator` の通常の CSS、表示待ち、入力、クリックは再利用できた。
  参加ボタンの `:has-text()` は構文エラーになったため、参加画面の単純な
  選択肢を `filter(has_text=...)` と `or_()` に変換した。
- この変換だけでは子で `window.feed is not a function` が発生し、8 件失敗。
  `page.on("framenavigated", attached)` を外すと再現する。
  既定の実行環境をフレームごとに追跡し、遷移後もその文書で評価する。
  Pydoll の非公開 `Frame._document_id` と `_frame_id_value` に依存する。
  切断試験も非公開のプロセス管理属性を参照する。版を変えたら要再検証。
- `storage_state` の架空の Cookie と localStorage をページで確認した。
  模擬デバイスでマイクとカメラの許可状態を確認した。
  初期化は文書読み込み中に走り、`expose_function` は非同期の戻り値と
  例外の両方をページへ返した。実認証、実機の権限要求、チャットは未検証。

## 試験結果

macOS、Python 3.12.9、Google Chrome 159.0.8154.113。
各列の接頭辞と行の末尾が共通試験 ID。成功は共通判定器との一致を表す。

| 末尾 | teams- | google_meet- | 観測結果 |
|---|---|---|---|
| main | 成功 | 成功 | 主で 1、2、3 を即時退出時まで回収 |
| child | 成功 | 成功 | 別オリジンの子でも末尾 137 サンプルまで一致 |
| retry | 成功 | 成功 | 初回拒否後に再送し、復旧を記録。欠落・重複なし |
| navigate | 成功 | 成功 | 子の遷移前に 1、遷移後に 2、3 を受理 |
| broken | 成功 | 成功 | 全送信拒否で保存ゼロ、不完全を検知・記録 |
| silent | 成功 | 成功 | 入室後の音声未受信。送信失敗なし |
| declined | 成功 | 成功 | 拒否を検出 |
| cancel | 成功 | 成功 | 許可待ち検出後に中止 |

追加試験では Edge の誤選択を検出・拒否した。起動引数をブラウザから読み戻し、
指定実行ファイルの一致と専用プロファイルが一つであることを確認した。
存在しない実行ファイルで起動エラー、起動した専用プロセスの強制終了で
ページ操作エラーを検出した。両者の例外型は同じ `Error` で、
どちらで生じたかは試験段階で区別する。中止・切断後のプロセス終了と
一時ディレクトリ削除も確認した。通常プロファイルは読み書きせず、
専用起動引数で分離を検査した。通常プロファイルの内容比較は行っていない。

別の試行では Chromium 148 のヘッドレスシェルで起動時にタブを取得できず、
全 16 件失敗。通常版の Chrome for Testing 148 は途中版で最初の入室前に
40 秒でタイムアウトし、残りは未実施。上表は Chrome 159 だけの結果。

## 依存

候補環境の 17 パッケージと版は `requirements.txt` に固定した。
直接追加は pydoll-python。配布物のライセンスファイルとメタデータで確認した。
Playwright と Join 用 Node.js は試験に不要。ブラウザ本体は別途必要。
本番配布、Windows ビルド、同梱容量の計測は行っていない。

| ライセンス | パッケージ |
|---|---|
| MIT | pydoll-python、annotated-types、attrs、pydantic、pydantic-core、typing-inspection |
| Apache-2.0 | aiofiles、aiosignal、frozenlist、multidict、propcache、yarl |
| Apache-2.0 AND MIT | aiohttp |
| PSF-2.0 | aiohappyeyeballs、typing-extensions |
| BSD-3-Clause | idna、websockets |
