// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { ChangeNote, PreflightNote, StatusNote } from "./status-note"

afterEach(cleanup)

const texts = { changedText: "更新した", unchangedText: "変更なし", unknownText: "不明" }

describe("StatusNote", () => {
  it("error は role=alert、それ以外は role を渡したときだけ付く", () => {
    render(<><StatusNote tone="error">失敗</StatusNote><StatusNote tone="muted">静か</StatusNote><StatusNote tone="muted" role="status">状態</StatusNote></>)
    expect(screen.getByRole("alert").textContent).toBe("失敗")
    expect(screen.getAllByRole("status")).toHaveLength(1)
  })
})

describe("ChangeNote", () => {
  it.each([[true, "更新した"], [false, "変更なし"], [null, "不明"]])("changed=%s で対応する文言を出す", (changed, text) => {
    render(<ChangeNote changed={changed} {...texts} />)
    expect(screen.getByRole("status").textContent).toBe(text)
  })

  it.each([false, null])("changed=%s の警告はアイコンを付けず赤字で出す（#3642）", (changed) => {
    render(<ChangeNote changed={changed} {...texts} />)
    const note = screen.getByRole("status")
    expect(note.className).toContain("text-destructive")
    expect(note.querySelector("svg")).toBeNull()
  })
})

describe("PreflightNote", () => {
  const body = (warning: { title?: string; impact?: string; remedy?: string }) => {
    const { container } = render(<PreflightNote warning={warning} />)
    return { summary: container.querySelector("summary")!, p: container.querySelector("p")! }
  }
  const marks = (p: Element, tag: string) => [...p.querySelectorAll(tag)].map((node) => node.textContent)

  // 長命トークンの対処文（services/llm/auth.py の LONG_LIVED_TOKEN_REMEDY）から、記号を含む部分をそのまま写したもの。
  const remedy = "`claude setup-token` で回転しない長命トークンを発行し、desktop の 設定 → Claude 長命トークン に貼り付けてください（CLI も同じ保存先を読みます）。"
    + "**シェルの rc に `export` しないでください** — `CLAUDE_CODE_OAUTH_TOKEN` は `claude login` の資格情報より優先されます（#2006）。"

  it("開いた全文は強調を太字、コマンド名を等幅で描き、記号を残さない（#3105 AC-3）", () => {
    const { p } = body({ title: "長命トークンが未設定です", impact: "影響（#1903 / #1976）。", remedy })
    expect(marks(p, "strong")).toEqual(["シェルの rc に export しないでください"])
    expect(marks(p, "code")).toEqual(["claude setup-token", "export", "CLAUDE_CODE_OAUTH_TOKEN", "claude login"])
    expect(p.querySelector("strong code")?.textContent).toBe("export")
    expect(p.textContent).toBe("影響（#1903 / #1976）。 claude setup-token で回転しない長命トークンを発行し、desktop の 設定 → Claude 長命トークン に貼り付けてください（CLI も同じ保存先を読みます）。"
      + "シェルの rc に export しないでください — CLAUDE_CODE_OAUTH_TOKEN は claude login の資格情報より優先されます（#2006）。")
  })

  it("見出しと全文は赤字で出し、警告のアイコンを付けない。開閉の印だけ残す（#3642）", () => {
    const { summary, p } = body({ title: "見出し", impact: "影響。", remedy: "対処。" })
    expect(summary.className).toContain("text-destructive")
    expect(p.className).toContain("text-destructive")
    expect(summary.querySelectorAll("svg")).toHaveLength(1)
  })

  it("見出しの 1 行は記号を解釈せず、届いた文字のまま出す（#3105 AC-3）", () => {
    const { summary } = body({ impact: "`doggies doctor env` を確かめる。", remedy: "" })
    expect(summary.textContent).toBe("`doggies doctor env` を確かめる。")
    expect(summary.querySelector("code")).toBeNull()
  })

  it("記号を含まない文はそのまま出す（#3105 AC-4）", () => {
    const { p } = body({ impact: "回転する資格情報で走ります（理由: not_built）。", remedy: "→ a_b と *.pptx を確かめる。" })
    expect(p.textContent).toBe("回転する資格情報で走ります（理由: not_built）。 → a_b と *.pptx を確かめる。")
    expect(p.querySelector("strong, code")).toBeNull()
  })

  it.each([
    ["閉じない強調", "注意 **ここから先", "注意 **ここから先", []],
    ["閉じない等幅", "注意 `ここから先", "注意 `ここから先", []],
    ["等幅の中の記号", "`a ** b` と `c ** d`", "a ** b と c ** d", ["code:a ** b", "code:c ** d"]],
    ["強調の中の等幅が含む記号", "**前 `x ** y` 後**", "前 x ** y 後", ["strong:前 x ** y 後", "code:x ** y"]],
  ])("%s は文字のまま残し、文を欠かさない", (_name, impact, text, expected) => {
    const { p } = body({ impact, remedy: "" })
    expect([...p.querySelectorAll("strong, code")].map((node) => `${node.tagName.toLowerCase()}:${node.textContent}`)).toEqual(expected)
    expect(p.textContent).toBe(`${text} `)
  })
})
