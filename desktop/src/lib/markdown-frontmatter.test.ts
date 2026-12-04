import { describe, expect, it } from "vitest"
import { stripFrontmatter } from "@/lib/markdown-frontmatter"

// 認識規則の共通の例（#3202）。domain（tests/domain/shepherd/test_minutes_frontmatter.py）と PDF 化
// （tests/services/test_markdown_pdf.py）に同じ例を置き、3 か所の複製がずれないようにする。
const CASES: [string, string][] = [
  ["---\ntitle: 会議\nagenda:\n- 予算\n---\n# 会議\n本文\n", "# 会議\n本文\n"],
  ["# 会議\n本文\n", "# 会議\n本文\n"],
  ["---\ntitle: 会議\n# 会議\n本文\n", "---\ntitle: 会議\n# 会議\n本文\n"],
  ["---\r\ntitle: 会議\r\n...\r\n# 会議\r\n", "# 会議\r\n"],
  ["---\n\n本文の段落\n\n---\n後半\n", "---\n\n本文の段落\n\n---\n後半\n"],
  ["---\n本文: 日本語の文\n---\n後半\n", "---\n本文: 日本語の文\n---\n後半\n"],
  ["---\nnote: a\n普通の文\n---\n後半\n", "---\nnote: a\n普通の文\n---\n後半\n"],
  ["---\n---\n本文\n", "---\n---\n本文\n"],
]

describe("stripFrontmatter（#3202）", () => {
  it.each(CASES)("%j", (input, body) => {
    expect(stripFrontmatter(input)).toBe(body)
  })

  it("Shepherd が書く frontmatter（引用符・null・空の一覧）を剥がす", () => {
    const minutes =
      "---\ntitle: '定例: #2 \"予算\" ''Q3'''\nstarted_at: '2026-11-14T10:30:00'\nduration_minutes: null\n" +
      "source_type: live_meeting\nparticipants: []\nagenda:\n- 予算\nlanguage: ja\nsession_id: 20261114-103000\n---\n# 定例\n"
    expect(stripFrontmatter(minutes)).toBe("# 定例\n")
  })
})
