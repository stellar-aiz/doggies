# 英語専用モデルの実機比較（#518）

#516 と同じ公開標本を再利用し、新候補だけを測る。前回の集計は上書きしない。
日英切替は同じ10組の順序を入れ替えた20件。実際の社内会議音声は使わない。
音声、認識結果、端末名、ユーザー名、作業パス、ログ全文は送らない。

## Windows での準備

#518 指定のチェックアウト直下で、新しい PowerShell を使う。
前回と同じ Windows x64、Python 3.12、Git、curl.exe を想定。
前回の素材があれば、追加のモデル取得は約783 MiB。仮想環境用の空きも必要。
素材がなければ #516 の公開音声なども取得する。管理者権限や設定変更は不要。

```powershell
$ErrorActionPreference = "Stop"
$bench = (Resolve-Path .\benchmarks\transcription).Path
$work = Join-Path $env:LOCALAPPDATA "doggies-asr-466"
if (!(Test-Path $work)) { New-Item -ItemType Directory -Path $work }
Set-Location $work
if (!(Test-Path env518)) {
  py -3.12 -m venv env518
  if ($LASTEXITCODE) { throw "環境作成に失敗" }
}
$python = (Resolve-Path .\env518\Scripts\python.exe).Path
& $python -m pip install --only-binary=:all: -r "$bench\requirements.txt" pyarrow==20.0.0 tokenizers==0.22.1 onnx-asr==0.13.0
if ($LASTEXITCODE) { throw "依存の準備に失敗" }
& $python "$bench\english_compare.py" setup
if ($LASTEXITCODE) { throw "準備または照合に失敗" }
```

## 測定

電源を接続し、同じ業務アプリを開いたまま業務上可能な範囲で通信を切る。
回線を切れない場合も接続状態を記録して進める。上と同じ PowerShell で実行する。

```powershell
& $python "$bench\english_compare.py" shared
Write-Host "交互認識の終了コード $LASTEXITCODE"
& $python "$bench\english_compare.py" measure
if ($LASTEXITCODE) { throw "測定に失敗" }
& $python "$bench\english_compare.py" report
if ($LASTEXITCODE) { throw "集計に失敗" }
& $python "$bench\verify_english.py" .\moon-en\english-summary.json
if ($LASTEXITCODE) { throw "検算に失敗" }
```

交互認識は各候補の前後に Haas を実行する。失敗したら直前に成功した方式と
停止箇所を記録する。測定は試行ごとに新しいプロセスを起動し、順番を交替する。
中断した場合は moon-en 内の english または switch で該当する試行の
parakeet または distil の未完了の jsonl だけ別名で保存し、測定を再実行する。
完了済み試行は照合して再利用する。集計は既存ファイルがあれば停止する。

## 返信

通信を戻して #518 に次の内容を返信する。

- 検算済みの moon-en/english-summary.json だけを添付
- CPU・メモリ・Windows の版、電源設定、準備時の権限、測定中の通信状態
- Haas との交互認識の成否、業務アプリへの影響、中断・再試行、未確認事項

## Mac での再現

[前回の評価環境](bilingual.md)の .venv/asr から実行する。
新しい作業場所を使う場合は先に [基本環境](README.md) を準備する。

```sh
B=../../benchmarks/transcription
uv pip install --python env/bin/python pyarrow==20.0.0 tokenizers==0.22.1 onnx-asr==0.13.0
env/bin/python "$B/english_compare.py" setup
for stage in shared measure report; do
  sandbox-exec -p '(version 1)(allow default)(deny network*)' env/bin/python "$B/english_compare.py" "$stage" || exit 1
done
env/bin/python "$B/verify_english.py" moon-en/english-summary.json
```

## 試験条件

両方式とも ONNX Runtime 1.32.0 の CPU、演算内4スレッド、区間ごとに独立した貪欲復号。
Parakeet は onnx-asr 0.13.0 の TDT 実装を使用する。
Distil-Whisper は80次元の特徴量を30秒に合わせ、時刻出力なし、
配布元の抑制トークンを適用し、終了記号がない場合は256トークンで打ち切る。
30秒を超える標本は拒否する。モデル版とファイルの照合値は
[取得一覧](english-models.json)、採点は #516 と同じ [集計処理](bilingual_report.py) を使う。

公開標本の出典は [AMI](https://huggingface.co/datasets/edinburghcstr/ami)
および [FLEURS](https://huggingface.co/datasets/google/fleurs)。
[区間の抽出と連結方法](bilingual.md)は前回と同じ。
