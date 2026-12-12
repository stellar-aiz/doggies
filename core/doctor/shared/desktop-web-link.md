## Desktop の返答文の Web リンク（#155）

返答文の `http://` / `https://` のリンク（Markdown のリンク・裸の URL・外部画像の代わりのリンク）を押すと、desktop は会話の画面を残したまま OS の既定のブラウザへ URL を渡す（plugin-opener の `open_url`。capability は `http://*` と `https://*` だけを許す）。`file:`・`javascript:`・不正な URL は渡さず、押しても何も起きない。

- 開けたときは何も残らない。ブラウザが出たかどうかは OS の側で、desktop は分からない。
- desktop applog `[web-link] failed scheme=<scheme> host=<host> reason=<理由>`: 渡したが開けなかった。画面はリンクの横に「ブラウザで開けませんでした」を出す。URL のパス・クエリ・フラグメントは残さない（個人情報・トークンが入りうる）。どのページかは利用者に聞く。
  - `reason=not_allowed`: capability の許可に当たらず断られた（古い desktop・許可の漏れ）。
  - `reason=open_failed`: OS が既定のブラウザを起動できなかった（既定のブラウザの未設定・関連付けの破損など）。
- 押したのに画面の案内も `[web-link]` 行も無く、ブラウザも出ないなら、リンクの押下が届いていない（古い desktop）。`navigation action=blocked` が同じ時刻にあれば、古い desktop がウィンドウ自体を移そうとして止められた。
