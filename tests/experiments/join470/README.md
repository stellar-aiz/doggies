# 会議参加の共通試験（#470・#473）

Python 3.12 以上の作業ツリーで実行します。現行方式にはリポジトリの
ブラウザ依存と Playwright 用 Chromium が必要です。既存の単体試験は
Node.js も使います。各候補の環境は独立させてください。

```sh
# リポジトリのルートで実行。準備済みの環境では最初の2行を省略できます。
uv sync --extra dev --extra browser
.venv/bin/python -m playwright install chromium
out=$(mktemp -d)
.venv/bin/python tests/experiments/join470/run.py --candidate baseline --out "$out/a"
.venv/bin/python tests/experiments/join470/run.py --candidate baseline --out "$out/b"
diff "$out/a/result.json" "$out/b/result.json"
```

比較では fixture_sha256、各試験の expected、status、受信した音声と trace を照合します。
未送信の末尾を直前の送信にまとめる場合があるため、attempts の差だけでは不合格にしません。
既存の出力先は拒否します。各実行はループバック上の別ポートを2つ使い、
試験ごとに新しいブラウザを開きます。実際の会議には接続しません。
模擬したのは参加画面、招待先、チャット送信、ログイン情報、音声トラックの入力です。
現行の入室判定、音声フック、ブラウザと Python 間の送受信、退出処理を動かし、
受信キューの内容を検査用に保存します。実際の認証、音声コーデック、
製品の最終録音ファイル、Windows の管理制限はこの結果から判断できません。

## 候補を追加する

#473 の同じ取り込み先から分岐し、`direct`、`pydoll`、`cdp-use` のうち
担当ディレクトリだけに `adapter.py` と環境の再現手順を置きます。
指定した1案だけを読み込むため、共通部分には他案の依存を追加しません。

```python
async def run(provider: str, scenario, url: str, work: Path) -> dict:
    # ページの受信関数として登録する前に、非同期の受理処理を包みます。
    deliver = scenario.wrap(accept)
    # 入室が確定したら、ブラウザ操作を共通シナリオに渡します。
    await scenario.play(feed, navigate)
    # 自案のブラウザで url を開いて操作し、受信した順の生データを保存します。
    # 次は通常入室時の返却例です。各値は実測から求めます。
    (work / "audio.f32").write_bytes(received_pcm)
    return {
        "events": ["joined", "left"],
        "incomplete": False,
        "reported": False,
        "recovered": False,
        "browser": version,
    }
```

`provider` は `teams` と `google_meet`。ローカルの `url` はそのまま開きます。
候補が担当するのは次の非同期操作です。試験 ID ごとの分岐は共通側に置きます。

- `accept(payload)` は音声の一括受理後に戻ります。ページには
  `scenario.wrap(accept)` を登録し、例外を送信元へ返します。
- `feed(role, ids)` は main（主）または child（speaker）で
  `window.feed(ids)` の完了を待ちます。
- `navigate(path)` は speaker を同じ子オリジンの指定パスに遷移させます。
- 許可待ち検出時に `scenario.cancel_on_lobby` が真なら参加処理を中止します。

模擬ページは音声を流す前に、各文書の読み込み時のパスと連番を自身のサーバーへ
送ります。共通側はサーバー別の記録を実行順に照合します。例えば child で
主フレームから同じ波形が届いても、trace が異なるため不合格です。
trace、attempts（送信回数）、fault（拒否の有無）、audio は共通側が算出します。

入室後の例では、退出ボタン操作後に「退出済み」を確認します。
`incomplete` は終了時の未回収、`reported` は不完全の診断記録、
`recovered` は再送成功の記録です。実測の追加項目は判定に影響しません。
各ケースの制限は40秒で、キャンセル時も専用プロセスを終了してください。

| 試験 ID の末尾 | 操作と判定 |
|---|---|
| main | 主フレームで `feed([1,2,3])` を呼び、直後に未送信分を回収して退出します |
| child | 別オリジンの子フレーム speaker で同じ操作をします |
| retry | child の Python 側の初回受理前に例外を返し、再送と復旧記録を確認します |
| navigate | 子で 1 を受信後、同じ子の /first から /second へ遷移し、2、3 を流して即時退出します |
| broken | child の全送信を拒否し、保存ゼロと不完全の検知・診断を確認します |
| silent | 入室後、音声を流さず退出します。送信失敗と区別します |
| declined | 入室拒否を検出し、events は declined のみとします |
| cancel | 許可待ちを検出して参加処理を中止し、events に lobby、cancel を順に残します |

全ケースで空の場合も audio.f32 を作ります。48 kHz モノラルのリトルエンディアン
浮動小数点32ビットで、値は連番を8で割ったものです。各区間は順に
4,800、4,800、137サンプルです。判定器は末尾まで全バイトを照合します。

result.json の commit は実行時の HEAD、baseline は共通実行器・模擬ページ・
現行アダプターの最終変更コミットです。比較には変更をコミットした状態を使います。
未実施は理由付きの InterruptedError、対象外は理由付きの NotImplementedError で
伝えます。他の例外と理由の欠落は失敗です。全件成功時のみ終了コードは 0 です。
出力にはローカルログも含むため、共有するのは匿名化した要約だけにしてください。
