# 日本語会議の文字起こし評価（#466）

製品と切り離した開発用の計測。認識器は試行ごとに一つに固定する。
ローカルの作業場所はリポジトリ直下の無視対象 `.venv/asr` を想定する。
会議録音をここへコピーしない。評価許可のある私有標本は対象プロジェクト内で扱う。

## 評価環境を準備する

Python 3.12、Git、curl がある環境を使う。以下は macOS の例。
初回の取得だけネットワークが必要。モデルや音声をリポジトリに含めない。

```sh
mkdir -p .venv/asr
cd .venv/asr
B=../../benchmarks/transcription
uv venv --python 3.12 env
uv pip install --python env/bin/python -r "$B/requirements.txt"
env/bin/python "$B/fetch.py" --large
env/bin/python "$B/prepare.py" fleurs public
```

`--large` は参考比較の Qwen3-ASR 1.7B も取得する。
Haas は [公式実行コード](https://github.com/third-intelligence/Haas-ASR/tree/e8764a8b01a3db66b1260eb43b424c3a3536828a/ondevice/onnx)
を固定し、INT8・CPU・ONNX デコーダー・逐語モードで測る。
Kanaria は Q8、貪欲探索、Qwen はどちらも Q5_K_M、CPU、日本語固定。
Apple は手元のビルド済み doggies-speech の絶対パスを
環境変数 `DOGGIES_SPEECH` に指定する。実機で日本語認識が使える場合に限る。

## 公開標本

[asr-ja-bench](https://huggingface.co/datasets/third-intelligence/asr-ja-bench/tree/e551d1db8e7922e5f3e4ab24ceb7f429400fc1ae)
の各セットで、文字列 `466/` と標本IDを連結した SHA-256 の昇順に先頭100件を採る。
配布元の正解文と補正後の正解文を照合し、16 kHz・モノラル・16 bit PCM に統一する。
正解文と音声は再配布しない。

- [FLEURS](https://huggingface.co/datasets/google/fleurs) 日本語テスト
  （Conneau ほか、2022、CC BY 4.0）は上記で取得する。
- [JVNV](https://sites.google.com/site/shinnosuketakamichi/research-topics/jvnv_corpus)
  （Xin ほか、2023、CC BY-SA 4.0）は配布元の jvnv_ver1.zip を
  `jvnv.zip` として作業場所に置き、次を実行する。
  16 kHz への変換は soxr を使う。

```sh
env/bin/python "$B/prepare.py" jvnv emotions
```

## 計測と集計

```sh
for engine in kanaria haas apple qwen qwen17; do
  env/bin/python "$B/run.py" public "$engine" --trial 1 --threads 4
done
env/bin/python "$B/score.py" public/*-1.jsonl
```

JVNV は public を emotions に変える。再実行は試行番号を変える。
試行ファイルには原文に相当する認識結果が残るので外部に出さない。
共有するのは集計値と測定条件のみ。生の出力が欠けた試行は集計できない。
読み込みは認識器の準備時間。Apple は発話ごとに起動し所要時間に含める。
処理時間には音声ファイル読み込みを含める。実時間係数は処理秒数÷音声秒数。
メモリは50ミリ秒間隔で取得した本体と子プロセスの常駐サイズ合計の最大値。
OS 側の別サービスと共有ページの影響があり、特に Apple との直接比較はできない。

文字誤り率は全編集距離の合計÷正解文字数の合計。失敗も空文字として採点する。
原文、NFKC・大小統一・空白句読点除去後、さらに読みへ変換した値を併記する。
小数点等の違いが正規化で消えるため、重要な数値は原文と照合する。
読みは機械変換の参考値。反復は2〜24文字の4連続以上または認識器の反復例外を
検出した件数であり、誤認識かどうかは別途確認する。無音には誤出力件数を用いる。

## 60分試験と公開用の集計

[Windows 手順](windows.md)と同じ固定標本を Mac でも使う。
`series.py` は製品のソースを使うため、リポジトリの中に配置したまま実行する。
Mac の現行方式で Apple を測る場合は先に `make speech` でビルドしておく。
`DOGGIES_SPEECH` は単体用で、長時間試験の現行方式は製品の自動検出に従う。
作業場所は上記と同じ。新しい試行では以前の試行と出力先を分ける。

```sh
env/bin/python "$B/series.py" setup
sandbox-exec -p '(version 1)(allow default)(deny network*)' env/bin/python "$B/series.py" measure
env/bin/python "$B/public_report.py" public.csv --large
```

`setup` は FLEURS の固定標本から約60分の `hour.wav` を作る。
`measure` は試験プロセスの通信を制限した上で3方式を各3回実行する。
OS の別サービスや端末全体の通信までは制限しない。
`summary.json` は固定標本のハッシュ、区間の連続性、実行方式、完了を検証した
9試行の集計。候補では評価専用プロセス内だけで認識関数を交換する。
共通の分割・無音除外・保存を通すので、単体の時間とは分けて読む。
`public.csv` は前節で完了した短い公開標本の集計。Apple との差は同じ発話を
対にして10,000回復元抽出した中央95%も併記する。参考候補を外す場合は
最後のコマンドの `--large` を省く。

単体テストはリポジトリ直下から評価用の Python で実行する。

```sh
.venv/asr/env/bin/python -m unittest discover -s benchmarks/transcription
```

比較図の再生成には、リポジトリの開発環境にある matplotlib を使う。
次の例はリポジトリ直下で実行する。出力先は未作成のファイルを指定する。

```sh
.venv/bin/python benchmarks/transcription/plot.py docs/history/asr-466/public.csv .venv/asr/再描画.png
```

## 受け取った実機結果の確認

```sh
python3 benchmarks/transcription/verify_summary.py docs/history/asr-466/mac.json --os macOS
python3 benchmarks/transcription/verify_summary.py summary.json --os Windows
```

固定標本の長さと正解文字数、認識方式、区間数、試行番号、完了状態を確認し、
処理時間の中央値と最大常駐メモリを再計算する。OS 名の異なる試行は拒否する。
集計ファイル単独では端末の実在やオフライン実行は確認できないため、
担当者の報告と対応づける。欠落や空出力は試行別の件数も確認する。
