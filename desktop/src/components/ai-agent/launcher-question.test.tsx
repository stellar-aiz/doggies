// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { applyLanguage } from "@/lib/i18n"
import { LauncherQuestion, LauncherTextarea } from "./launcher-question"
import { BasicLauncher } from "./basic-launcher"

vi.mock("@/components/layout", () => ({
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), openTree: vi.fn() }),
}))

beforeEach(() => applyLanguage("ja"))
afterEach(() => {
  applyLanguage("ja")
  cleanup()
})

describe("LauncherQuestion", () => {
  it("印は mark を渡したときだけ付き、必須は赤・任意は灰色で出る", () => {
    const { rerender } = render(<LauncherQuestion label="質問">答え</LauncherQuestion>)
    expect(screen.getByText("答え")).toBeTruthy()
    expect(screen.queryByText(/必須|任意/)).toBeNull()
    rerender(<LauncherQuestion label="質問" mark="required">答え</LauncherQuestion>)
    expect(screen.getByText("（必須）").className).toContain("text-destructive")
    rerender(<LauncherQuestion label="質問" mark="optional">答え</LauncherQuestion>)
    expect(screen.getByText("（任意）").className).toContain("text-muted-foreground")
  })

  it("英語 UI では印が英語になる", () => {
    applyLanguage("en")
    const { rerender } = render(<LauncherQuestion label="Q" mark="required" />)
    expect(screen.getByText("(required)")).toBeTruthy()
    rerender(<LauncherQuestion label="Q" mark="optional" />)
    expect(screen.getByText("(optional)")).toBeTruthy()
  })
})

describe("LauncherTextarea", () => {
  it("高さは 3 行に固定される", () => {
    render(<LauncherTextarea />)
    expect(screen.getByRole("textbox").getAttribute("rows")).toBe("3")
  })
})

describe("共通ランチャーの英語表示", () => {
  it("内蔵の質問文と印に日本語が出ない", () => {
    applyLanguage("en")
    const noop = vi.fn()
    const { container, rerender } = render(<BasicLauncher title="案件の学びのまとめ" prompt="/project-knowledge"
      question="特に残したい学びや、共有で伏せたいことがあれば" localizeCopy onSubmit={noop} />)
    const ja = /[぀-ヿ一-鿿（）]/
    const questionTexts = () => Array.from(container.querySelectorAll("p.text-foreground")).map((p) => p.textContent ?? "")
    for (const t of questionTexts()) expect(t).not.toMatch(ja)
    rerender(<BasicLauncher title="Plugin's title" prompt="/p:go" question="生の問い" onSubmit={noop} />)
    expect(screen.getByText("生の問い")).toBeTruthy()
    expect(screen.getAllByText("(optional)")).toHaveLength(2)
  })
})
