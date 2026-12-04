# 第三者のライセンス表示

v2 の一部の考え方は、次のソフトウェアを参考にしています。

## carnot-tech/consulting-pptx-skill

https://github.com/carnot-tech/consulting-pptx-skill

```
MIT License

Copyright (c) 2026 Carnot AI Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```


## rhodopsin

`render` の画像化に使う独立 CLI（Rust。https://github.com/stellar-aiz/rhodopsin、Stellar AIz のオリジナル）。このスキルには同梱せず、doggies が自身の配布物に組み込んで用意する。rhodopsin に組み込まれた第三者ライブラリとそのライセンスは、doggies の部品表と告知（`doggies deps sbom`・`doggies deps notices`）に載っている。


## 同梱フォント（fonts/）

検品の画像化（rhodopsin と、グラフの近似画像の matplotlib）で使う。資料（PPTX）には埋め込まない。詳細は `fonts/README.md`。

- Noto Sans CJK JP（Regular・Bold。Shift_JIS の範囲＋よく使う記号に絞ったサブセット）— Copyright 2014-2021 Adobe, with Reserved Font Name 'Source'. SIL Open Font License 1.1（`fonts/OFL_NotoSansCJK.txt`）
- Gelasio（Regular・Bold。latin）— Copyright 2022 The Gelasio Project Authors. SIL Open Font License 1.1（`fonts/OFL_Gelasio.txt`）
