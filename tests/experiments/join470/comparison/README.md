# 会議参加と収音の比較（#477、2026-12-25）

4方式で模擬会議16件ずつが成功。候補の依存を既存ロックに合わせても
3方式で16件ずつ成功した。Windows 配布物と実会議の同等性は未確認。

## 同じ入力での結果

macOS arm64、Python 3.12.9。共通基準 1599427、分岐点 add1719。
現行は Playwright 1.60.0 と Chromium 148.0.7778.96、
候補は通常版 Chrome 159.0.8154.113 をヘッドレスで使用。
各セルは Teams / Google Meet の順。各方式の初回各1回について、
左端に teams- または google_meet- を付けると試験 ID になる。

| 試験 | 現行 | 自前 | Pydoll | cdp-use | 実測 |
|---|---|---|---|---|---|
| main | ○/○ | ○/○ | ○/○ | ○/○ | 主で 1、2、3 を受信 |
| child | ○/○ | ○/○ | ○/○ | ○/○ | 別オリジンの子で同じ連番 |
| retry | ○/○ | ○/○ | ○/○ | ○/○ | 初回拒否後に復旧を記録 |
| navigate | ○/○ | ○/○ | ○/○ | ○/○ | 子の遷移前に 1、遷移後に 2、3 |
| broken | ○/○ | ○/○ | ○/○ | ○/○ | 全送信拒否。0バイト、不完全を記録 |
| silent | ○/○ | ○/○ | ○/○ | ○/○ | 0バイト、送信失敗なし |
| declined | ○/○ | ○/○ | ○/○ | ○/○ | 拒否を検知 |
| cancel | ○/○ | ○/○ | ○/○ | ○/○ | ロビー検知後に中止 |

○ は期待値と一致。上4行は各38,948バイト。退出直前の137サンプルまで
欠落・重複なし。退出前の受信キューを検査し、実会議の最終ファイルは検査していない。
追加試験は同じ現行結果を再利用し、候補だけ各1回再実行。計112件。
Pydoll は別試行で Chromium 148 の軽量版ではタブを取得できず16件失敗した。
通常版 Chrome での成功とは分ける。

## 保守・障害対応

| 方式と手順 | 再利用と追加保守 | 架空の認証・隔離・診断 |
|---|---|---|
| [現行](../README.md) add1719 | 現行の入退室・受信・回収。ブラウザとドライバーの管理を委譲 | 模擬認証。今回の共通試験に実ログイン・強制切断は含まない |
| [自前](../direct/) 3dcdcd6 | 収音スクリプトを流用。要求配送、入室、受信、回収を自作 | Cookie・ローカルストレージ復元。専用起動引数を確認。遷移中の切断を検出し専用ログに記録 |
| [Pydoll](../pydoll/) 98fbd17 | 既存セッションを流用。選択子変換、子の文書取得に非公開 API | 両状態を復元。専用起動引数を確認。起動・切断が同じ例外型。Edge 指定で Chrome が起動し不一致を拒否 |
| [cdp-use](../cdp-use/) f5c5963 | 公開 API に通信を委譲。既存の受信・回収を流用。文書ごとの応答と画面待機は自作 | Cookie 復元、別プロファイルの値を保全。応答待ちの切断を検知。既存ログに段階を記録 |

各候補の補助試験も各環境で実施。各回、自前3件、Pydoll 5件、cdp-use 5件成功。
起動失敗、専用プロセス終了と一時領域削除を含む。Pydoll の Edge 明示起動は
各回1件未実施（未設置）。別プロセスの子、受理直後の応答消失は未確認。

## Windows x64 の依存差

8efac08 のビルド設定を一時コピーし、Join 用の依存だけを入れ替えた。
共通83件を除く Python 部品について Windows wheel の実バイト数を計測。
圧縮は取得した wheel 自体、展開は ZIP 内ファイル長の合計。各1回。
SBOM 列は scripts/gen_sbom.py の出荷対象 Python 集合（全 OS の和集合）。
build 列は Windows 用ビルドツールを含む解決件数。いずれも本体を除く。

| 方式 | build | SBOM | 差し替え部分 | 圧縮 | 展開 | 圧縮差（対現行） |
|---|---:|---:|---:|---:|---:|---:|
| 現行 | 91 | 86 | 3 | 38,156,609 | 110,338,372 | 基準 |
| 自前 | 89 | 84 | 1 | 178,693 | 660,785 | −37,977,916 |
| Pydoll | 98 | 93 | 10 | 1,525,613 | 5,267,467 | −36,630,996 |
| cdp-use | 90 | 85 | 2 | 529,197 | 1,851,167 | −37,627,412 |

- 現行は playwright 1.60.0（Apache-2.0）、pyee 13.0.1（MIT）、
  greenlet 3.5.1（MIT AND PSF-2.0）。会議用 node.exe は
  playwright の中に91,694,408バイト。Node 本体と第三者の告知は別途必要。
- 候補は共通で websockets 16.0（BSD-3-Clause）。自前はこれのみ。
  cdp-use はさらに cdp-use 1.4.5（MIT）。既存の httpx 等の版は維持できた。
- Pydoll はさらに pydoll-python 3.0.1（MIT）、aiohappyeyeballs 2.7.1
  （PSF-2.0）、aiohttp 3.14.5（Apache-2.0 AND MIT）、
  aiofiles 25.1.0、aiosignal 1.4.0、frozenlist 1.8.0、multidict 7.3.0、
  propcache 0.5.4、yarl 1.25.1（後半6件は Apache-2.0）。

現行は Python → Playwright の Node ドライバー → ブラウザ、
候補は Python → ブラウザ。候補の差し替え部品に Playwright・node.exe はなく、
全方式で Chromium 本体は差し替え部品に含まない。他機能の Node は別扱い。
Windows 上の実プロセス、最終 SBOM、展開後の配布物、圧縮後のインストーラーと
その差分は全方式で未測定。実行環境が macOS で候補は実験専用のため。
上の差を配布削減量に換算しない。

## 追試

1. 各リンクのコミットを独立した作業ツリーに展開し、各 README の専用環境で
   補助試験と共通試験を実行。出力先は同一の親の下で baseline、direct、
   pydoll、cdp-use に分ける。自前と cdp-use は JOIN470_BROWSER、
   Pydoll は JOIN475_BROWSER に同じ Chrome を指定する。
2. 比較側のリポジトリ直下で次を実行。成功以外は非ゼロで終了する。

   ```sh
   python -m tests.experiments.join470.comparison.compare "$out"
   ```

   コミット・主要依存・入力・試験 ID・期待値・成功時の音声を照合。
   失敗、未実施、対象外は区別し、結果がない案は未測定として別記する。
   打ち切りは最小再現と理由を候補側に記録する。今回は打ち切りなし。
   生ログは共有しない。
3. 追加試験用に 8efac08 の pyproject.toml と uv.lock を別々の空の
   一時領域へ複製。uv 0.11.8 で windows-join の Windows 条件を保ち、
   playwright の指定を順に websockets==16.0、pydoll-python==3.0.1、
   cdp-use==1.4.5 に置換。現行は無変更。候補だけ uv lock --python 3.12。
   uv export --frozen --extra build --no-dev --no-hashes --no-emit-project
   --no-annotate の出力を Windows AMD64、CPython 3.12.9 の条件で絞る。
   各候補の requirements.txt と同名の項目を解決後の版で別環境へ導入し、
   1、2を再実行。比較時に --resolved を付ける。
4. scripts/gen_sbom.py の _shipped_python_packages() を各一時領域を
   REPO_ROOT として呼ぶ。差分の各 wheel は lock の cp312・win_amd64、
   次に py3-none-win_amd64、最後に汎用版の順で選択し SHA-256 を照合。
   ファイル長と zipfile の file_size を合算する。

## 本番切り替え前の追加測定

Windows x64 の隔離環境で同一 Python、同一モデルと圧縮設定を固定する。
各候補の実装を試験用コピーで接続し、scripts/doggies-desktop.spec の
現行ドライバー検査を各方式の実在検査に差し替える。現行の検査は残す。
desktop-release.yml の Windows 手順で未署名の試験用ビルドを行い、
同じモデルパックを使った NSIS のファイル長と、クリーンインストール先の
ファイル長合計を実測。各案の現行差、プロセス親子関係、SBOM と実ファイルの
差分、告知文、ブラウザ本体の混入有無を記録する。タグ作成・署名・公開はしない。

macOS・Linux の任意依存 browser とセットアップを保つ。
connector_runtime の任意の Playwright 利用、connector_meeting_session の
storage_state 互換、listen の事前検査、build_identity と doctor の診断を
別途確認する。コネクターが Playwright を要するなら除去効果は再計測する。

## 判断記録

[本番の方式と次の検証対象を決めた理由](../../../../docs/history/20261225_join_control.md)
に、未確認項目と切り替え前の条件を整理した。
