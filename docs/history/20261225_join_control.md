---
date: 2026-12-25
kind: decision
principles: [confinement, provider, minimum-deps, determinism, observability]
---

# 会議参加は現行維持、次の検証は cdp-use を優先する（#470・#478）

## 決定

Windows は Playwright と既存 Edge の構成を維持する。次の実機検証は
cdp-use 1.4.5 を優先し、自前 CDP を対案とする。Pydoll 3.0.1 は見送る。
本番移行・配布の承認は含まない。#437 の実機確認も残る。

## なぜ

[比較表](../../tests/experiments/join470/comparison/README.md) と
[共通試験](../../tests/experiments/join470/README.md) を判断根拠とした。

- AC-1〜3。模擬会議は各16件成功。再送と遷移後も末尾まで一致し、
  回収不能を記録した。現行には既存の入室判定とコネクター連携がある。
  候補では実認証、画面の変化、受理直後の応答消失への対応が未確認。
- AC-4。cdp-use は別プロファイルの状態を保持し、切断時の待機解除と
  既存ログへの記録を確認。公開 API に通信を任せ、収音の受理・回収は
  製品側に残せる。ただし[二重購読](https://github.com/browser-use/cdp-use/issues/26)
  で後の処理だけが残り、[待機取消](https://github.com/browser-use/cdp-use/issues/27)
  後も応答前の要求が残る。試作の単一購読を守り、長時間の取消・遅延応答・
  終了時の解放を確認する。自前案は通信の配送と終了処理、運用診断も自分で保守する。
  Pydoll は Edge 指定で Chrome を起動し、子の文書取得に非公開 API が必要だった。
- AC-5。出荷対象の Python 依存は現行86、自前84、Pydoll 93、cdp-use 85件。
  自前に対する cdp-use の追加は MIT の1件、Windows wheel で350,504バイト。
  通信処理を委譲する利点を優先する。インストーラーの容量、最終 SBOM、
  実プロセスは Windows 環境がなく未測定。
- AC-6。実機で後述の条件を満たすまで本番採用は保留。cdp-use の保守・
  切断対応が難しければ自前案を再評価し、どちらも未達なら現行を維持する。
  [fastcdp](https://github.com/AnswerDotAI/fastcdp) は通信の委譲範囲が重なり、
  [Pyppeteer 2.0.0](https://pypi.org/project/pyppeteer/2.0.0/) は
  websockets 10 系を要求し既存の16系と両立しないため試作を省いた。

再評価には管理下の Windows で Edge の起動先とポリシー、入室、相手の確認発言の
保存、退出、専用領域の削除、隔離と秘密を含まない診断を確認する。
コネクターのログイン復元と他 OS の動作を保ち、同条件で配布量と告知義務を照合する。
切り替え前に旧版を保持し、異常時には専用プロセスを終了して旧版に戻し、
再入室・保存まで確認する。実機確認は別途許可を得た検証会議で行う。
