# 同梱フォント（検品の画像化用）

`deck_tools.py render`（rhodopsin）が、環境に日本語フォントが無くても画像にできるように同梱している。資料（PPTX）には埋め込まない。PowerPoint で開いたときの見た目には関係しない。

| ファイル | 元のフォント | 当てる書体（PowerPoint 側） | ライセンス |
|---|---|---|---|
| NotoSansCJKjp-Regular-subset.otf / -Bold-subset.otf | Noto Sans CJK JP（noto-cjk 2.004） | Meiryo UI・游ゴシック・MS ゴシックなどの日本語、Arial などの欧文 | SIL OFL 1.1（`OFL_NotoSansCJK.txt`） |
| Gelasio-Regular.ttf / Gelasio-Bold.ttf | Gelasio（@fontsource/gelasio の latin） | Georgia（字幅が Georgia と同じになるよう作られた書体）・Times New Roman | SIL OFL 1.1（`OFL_Gelasio.txt`） |

- Noto Sans CJK JP は、容量を抑えるため Shift_JIS（CP932）の範囲の文字と、よく使う記号（①・→・■・※ など）だけに絞っている（約1.1万字、各3.7MB）。名前は元のまま（予約名 "Source" を含まないため OFL 上の改名は不要）
- 範囲外の文字（JIS 第3・第4水準の漢字、絵文字など）は「〓」に置き換えて描き、`[render]` に文字を出す（資料は直さない）
- 作り直し方：`brand/make_fonts.py`
