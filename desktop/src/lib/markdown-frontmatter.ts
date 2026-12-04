// 文書の先頭の frontmatter をプレビューに出さない（#3202）。議事録の共通項目（title・participants 等）は
// 機械が読むためのもので、本文ではない。編集画面は原文のまま見せる。
//
// 認識規則は src/doggies/domain/shepherd/minutes.py と src/doggies/services/markdown_pdf.py の複製で、
// 3 か所を揃える。1 行目が `---`、閉じが `---` か `...` の行。中身の 1 行目が `key:` の行で、全行が YAML の
// mapping らしい形（`key:` / `- 要素` / 字下げした続き / `#` の注釈 / 空行）のときだけ剥がす。本文が水平線
// `---` で始まる文書を誤って剥がさないため（YAML の解析器は足さない）。

const OPEN = /^---[ \t]*$/
const CLOSE = /^(?:---|\.\.\.)[ \t]*$/
const KEY = /^[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?$/
const LINE = /^(?:[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?|[ \t]*-(?:[ \t][^\n]*)?|[ \t]+[^ \t\n][^\n]*|[ \t]*#[^\n]*|[ \t]*)$/

/** 先頭の frontmatter を除いた本文。frontmatter が無ければ入力をそのまま返す。 */
export function stripFrontmatter(markdown: string): string {
  const lines: string[] = []
  let pos = 0
  while (pos < markdown.length) {
    const newline = markdown.indexOf("\n", pos)
    const end = newline === -1 ? markdown.length : newline + 1
    let line = markdown.slice(pos, end)
    if (line.endsWith("\n")) line = line.slice(0, -1)
    if (line.endsWith("\r")) line = line.slice(0, -1)
    if (lines.length === 0) {
      if (!OPEN.test(line)) return markdown
    } else if (CLOSE.test(line)) {
      const block = lines.slice(1)
      if (block.length > 0 && KEY.test(block[0]) && block.every((item) => LINE.test(item))) return markdown.slice(end)
      return markdown
    }
    lines.push(line)
    pos = end
  }
  return markdown
}
