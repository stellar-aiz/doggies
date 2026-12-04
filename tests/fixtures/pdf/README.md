# PDF の試験用ファイル（#3140 / #3337）

PDF の中の「動くもの」の検知（`desktop/src-tauri/src/pdf_guard.rs`・`src/doggies/services/pdf_sanitize.py`）と無害化のテストに使う。
顧客データではなく、手で組み立てた最小の PDF。`expected_scan.json` は両方の検知が同じ結果を出すことを固定する。

| ファイル | 中身 |
|---|---|
| `clean_pages5.pdf` | 文字だけの 5 ページ |
| `js_launch_uri.pdf` | 開いたときの JavaScript・名前付き JavaScript・Launch・URI・JavaScript のリンク |
| `objstm_js.pdf` | 開いたときの JavaScript を、Flate で圧縮したオブジェクトストリームの中に置いたもの |
| `hex_name_js.pdf` | 名前を `#xx` で書き換えたもの（`/J#61vaScript`） |
| `widget_aa_js.pdf` | フォームの入力欄に、キー入力などで動く JavaScript（`/AA`） |
| `fake_html.pdf` | 拡張子だけ `.pdf` で、中身は HTML |
