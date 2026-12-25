# Windows 実機試験の手順（#486）

目的は、GPU を使わない Windows x64 端末で現行の Qwen、Haas、Kanaria を
比較すること。実会議の録音は不要。FLEURS 日本語100発話を同じ順で繰り返し、
60分を超えた最初の発話末で止める。正解文も同じ順で連結する。
独立した発話の数は100件のままなので、この試験から会議精度は推定しない。

## 1. オンラインで準備

評価時の製品版を使うため、リポジトリ直下から通常ユーザーの PowerShell で次を実行する。
以降は作成した作業場所を使う。標準変更後の製品では当時の Qwen の測定条件を再現できない。

```powershell
git worktree add --detach ../doggies-asr-466 81df7f0d686e3afdd1f223af0c229e39e1e0f2d2
Set-Location ../doggies-asr-466
```

Git、curl.exe、Python 3.12 x64、空き容量は余裕をみて 6 GB 程度を想定。
使用中の環境を変更しないよう、新しい作業ディレクトリを作る。
会社の管理ポリシーで実行できない場合は、制限を変更せず失敗箇所を報告する。

```powershell
$bench = (Resolve-Path .\benchmarks\transcription).Path
$work = Join-Path $env:LOCALAPPDATA "doggies-asr-466"
New-Item -ItemType Directory -Path $work -ErrorAction Stop
Set-Location $work
py -3.12 -m venv env
$python = (Resolve-Path .\env\Scripts\python.exe).Path
& $python -m pip install --only-binary=:all: -r "$bench\requirements.txt"
& $python "$bench\series.py" setup
```

最後のコマンドでモデル、実行コード、公開標本を取得・照合する。
使う認識器は試験用ディレクトリのもの。インストール済み Doggies の設定、
モデル、会議プロジェクトは書き換えない。

## 2. 測定

許可されている範囲でオフラインにして実行する。業務接続を切れない場合は
接続状態を報告する。電源を接続し、スリープや別の重い処理を避ける。
普段開いている業務アプリの有無、体感上の操作への影響を記録する。

```powershell
& $python "$bench\series.py" measure
```

3方式を毎回別プロセスで順番を変えて各3回測る。既存の試行を上書きしない。
停止した場合は、完了した試行を残し、失敗した試行のフォルダだけ別名にして
同じコマンドを再実行できる。失敗した事実も報告する。
所要時間は音声のコピーを除き、準備・分割・認識・途中保存・最終稿確定を含む。
現行は製品のスレッド数設定と再試行を使う。候補は4スレッドで認識部分だけを
差し替え、同じ区間分割・無音除外・保存を使う。候補から他モデルへの切替はない。

## 3. GitHub への返信

音声、書き起こし、端末名、ユーザー名、作業パス、実行ログの全文は送らない。
9試行の区間の連続性・入力の一致を確認後に作られる `summary.json` だけを添付し、
次の事項を記す。失敗時は個人情報を除き、どの手順で何が起きたかを記す。

- CPU 型番、メモリ容量、Windows バージョン、電源設定
- 管理者権限なしで準備できたか。測定中の接続状態
- 普段の業務アプリを開いた状態での影響、停止・再試行の有無
- 想定外の挙動と未確認事項
