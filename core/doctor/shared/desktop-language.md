## Desktop 表示言語（#2419）

利用者が提供した desktop applog の `[i18n]` を読む。confined なこの stage から project 外のログを直接取得しない。記録は `phase` / `outcome` / `language`（ja・en）/ `window`（main・settings）/ `exception`（例外の型だけ）。

- `restore`: `default` は未保存のため日本語、`restored` は保存値、`unsupported` は未対応値のため日本語。`failed` は storage 読取失敗で日本語へ戻した。
- `save failed` は保存失敗で切替を適用せず、`send failed` は保存・現在画面への適用は済んだが別ウィンドウへの通知に失敗した。後者は再表示時に保存値を復元する。
- `subscribe failed` は Tauri の購読失敗。`receive rejected` は ja/en 以外のイベントを無視した。`receive succeeded` は受信して適用し、再送しない。`unsubscribe succeeded` は購読解除。
- `apply succeeded` は表示言語と HTML lang の更新。`title failed` は設定ウィンドウの native title 更新失敗。
- `fallback missing_translation` と `missing key:` は英語リソース欠落で日本語を表示した。キーは固定 UI 文言だけで、入力やファイル名ではない。例外本文・未対応保存値・不正イベントの値はログに載せない。
