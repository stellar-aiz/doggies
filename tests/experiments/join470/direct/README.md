# Python から直接 CDP を使う参加・収音試験（#474）

共通の分岐点は `add1719`。共通ファイルの最終変更（結果の `baseline`）は
`1599427`。候補のコミットは実行時の `result.json` の `commit` に記録される。
比較時には変更のない作業ツリーで実行する。

## 再現手順

リポジトリ直下で専用環境を作り、`JOIN470_BROWSER` にインストール済みの
Edge 実行ファイルを指定する。以下は代替検証で使った macOS の例。

```sh
out=$(mktemp -d)
uv venv --python 3.12 "$out/venv"
py="$out/venv/bin/python"
uv pip install --python "$py" -r tests/experiments/join470/direct/requirements.txt
export JOIN470_BROWSER="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
"$py" -m compileall -q tests/experiments/join470/direct
"$py" -m unittest tests.experiments.join470.direct.test_direct
"$py" tests/experiments/join470/run.py --candidate direct --out "$out/a"
"$py" tests/experiments/join470/run.py --candidate direct --out "$out/b"
diff "$out/a/result.json" "$out/b/result.json"
```

追加依存は websockets 15.0.1（BSD-3-Clause、推移依存なし）。参加試験には
Playwright、Node.js、Join 用 node.exe は不要。Python 3.12.9 と
Google Chrome 159.0.8154.113 のヘッドレス実行で検証した。
ブラウザ未指定時は共通実行器が PATH 上の msedge を使い、追加試験はスキップする。
試験ごとにポートを自動割り当てし、一時プロファイルを削除する。
ローカル出力は共有しない。送信回数の差は共通の比較手順に従って扱う。

## 結果

両列の接頭辞と試験名をハイフンでつなぐと共通試験 ID になる。
各ケースで架空の Cookie と localStorage を注入し、主文書での読み戻しと
マイク・カメラの許可状態を実測した。共通の合否判定は変更していない。

| 試験名 | teams | google_meet | 観測結果 |
|---|---|---|---|
| main | 成功 | 成功 | 主で 1、2、3。退出直前の137サンプルまで一致 |
| child | 成功 | 成功 | 別オリジンの子で 1、2、3。全バイト一致 |
| retry | 成功 | 成功 | 初回拒否、再送後に復旧を記録。欠落・重複なし |
| navigate | 成功 | 成功 | 子で 1 を回収し、新文書で 2、3 を受信 |
| broken | 成功 | 成功 | 全送信拒否、保存ゼロ。録音不完全を検出し記録 |
| silent | 成功 | 成功 | 送信ゼロ、無音の記録あり。録音不完全の記録なし |
| declined | 成功 | 成功 | 拒否を検出、入室なし |
| cancel | 成功 | 成功 | 許可待ちを検出して中止 |

追加試験では模擬通信で逆順応答、別セッションからの同一 ID、通知の配送を確認。
存在しない実行ファイルで起動段階の失敗を記録した。実ブラウザで子の遷移を
保留して接続を閉じると、待機は4秒以内に失敗し、操作段階の接続断を記録した。
起動引数のプロファイル指定は試験用の1件のみ。専用プロセスの終了と一時領域の
削除を確認した。通常プロファイルの内容にはアクセスしていない。

## 現行との差と移行に残る作業

- 現行の収音処理をソースから定数として読み、各文書の生成時に登録する。
  Python 側で要求と応答の対応、通知の配送、文書ごとの送信結果の返却、
  一括復号、遷移前と退出時の回収を担う。受理直後の応答消失や予期しない
  遷移時の保証、回収が応答しない場合の状態取得、運用ログとの統合は未対応。
- 現行の参加クラスが扱う実画面の変化や再試行、多言語、チャットは対象外。
  模擬画面の操作と判定に限定し、同じページの実行文脈を追跡した。
  別プロセスの子フレームには追加の接続・初期化処理が必要。
- 実認証、実機の音声入出力、Windows 版 Edge の管理制約やプロセス終了時の
  挙動は未検証。採用判断は #478 に残す。
