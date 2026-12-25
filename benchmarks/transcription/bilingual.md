# Windows で英語会議・日英切替を検証する（#516）

#490 の公開音声試験を実行した Windows x64 端末を想定。
前回のモデルと公開標本を再利用し、今回の仮想環境・結果は分ける。
準備にネット接続、Git、curl.exe、Python 3.12 x64 が必要。
組織の管理設定は変えない。実会議の持ち込みや製品の設定変更は不要。

## 1. オンラインで準備

#516 で指定されたチェックアウトの直下で、新しい PowerShell を開く。
前回の作業場所がない場合も自動で公開素材を取得する。
以前のファイルに差がある場合は上書きせず停止する。

```powershell
$ErrorActionPreference = "Stop"
$bench = (Resolve-Path .\benchmarks\transcription).Path
$work = Join-Path $env:LOCALAPPDATA "doggies-asr-466"
if (!(Test-Path $work)) { New-Item -ItemType Directory -Path $work }
Set-Location $work
if (Test-Path env516) { throw "env516 は作成済みです。再開時は手順2へ" }
py -3.12 -m venv env516
if ($LASTEXITCODE) { throw "環境作成に失敗" }
$python = (Resolve-Path .\env516\Scripts\python.exe).Path
& $python -m pip install --only-binary=:all: -r "$bench\requirements.txt" pyarrow==20.0.0 tokenizers==0.22.1
if ($LASTEXITCODE) { throw "依存の準備に失敗" }
& $python "$bench\bilingual.py" setup
if ($LASTEXITCODE) { throw "公開標本の準備に失敗" }
```

初回は英語130区間、日英切替20区間を準備する。
準備をやり直す場合は、失敗したコマンドから再開する。

## 2. 同じ端末で測る

AC 電源を接続し、業務上可能な範囲で通信を切る。切れなければ接続状態を記録する。
同じ PowerShell で実行する。新しい画面で再開する場合は手順1の最初の5行と
`$python = ...` を再実行する。先頭の交互認識で失敗しても個別評価の可否を記録する。

```powershell
& $python "$bench\bilingual.py" shared
Write-Host "交互認識の終了コード $LASTEXITCODE"
& $python "$bench\bilingual.py" measure
if ($LASTEXITCODE) { throw "認識試験に失敗" }
& $python "$bench\bilingual_report.py"
if ($LASTEXITCODE) { throw "集計に失敗" }
```

英語は各3回、日英切替は4方式を1回ずつ。途中で停止したら、
`moon-en/english` または `moon-en/switch` の中断した試行の
`.jsonl` だけ別名へ退避し、手順2から再実行する。
完成済みの試行は再利用する。提出済みの集計ファイルは上書きしない。

## 3. #516 に返信する

通信を元に戻して `moon-en/bilingual-summary.json` だけを添付する。
音声、認識文、端末名、作業パス、ログ全文は送らない。

- CPU、メモリ、Windows の版、電源、接続状態、管理者権限の要否
- 交互認識の成否と ONNX Runtime の版、業務アプリの起動状況や操作への影響
- 中断と再試行の有無、未確認事項。停止した場合は手順と個人情報を除いた原因だけでも可

## Mac で再現する

[基本の評価環境](README.md)の `.venv/asr` から実行する。
製品に追加する依存はない。既存結果のない評価用作業場所を使う。

```sh
B=../../benchmarks/transcription
uv pip install --python env/bin/python pyarrow==20.0.0 tokenizers==0.22.1
env/bin/python "$B/bilingual.py" setup
for stage in shared measure; do
  sandbox-exec -p '(version 1)(allow default)(deny network*)' env/bin/python "$B/bilingual.py" "$stage" || exit 1
done
env/bin/python "$B/bilingual_report.py"
```

[AMI](https://huggingface.co/datasets/edinburghcstr/ami)（Edinburgh CSTR、CC BY 4.0）の
ihm テスト先頭ファイルを発話 ID の SHA-256 順に並べる。1〜15秒の英単語のある
先頭100件を通常標本とし、残りから指定名称、数詞を各15件、重複なく追加。
[FLEURS](https://huggingface.co/datasets/google/fleurs) 日本語の固定標本と英語の先頭10件を
250ミリ秒の無音で連結し、順序を反転した20件を別集計する。
公開標本の切り出し・連結は評価端末内で行い、原音と書き起こしを再配布しない。
