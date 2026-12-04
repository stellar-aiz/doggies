// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { applyLanguage } from "@/lib/i18n"
import { LauncherFocusProvider } from "./launcher-focus"

let selectedPaths: string[] = []
const toggle = vi.fn()
const openTree = vi.fn()
vi.mock("@/components/layout", () => ({
  useSelectedPaths: () => ({ paths: selectedPaths, toggle, openTree }),
}))

import { BasicLauncher, composeBasicPrompt } from "./basic-launcher"

beforeEach(() => { selectedPaths = []; applyLanguage("ja") })
afterEach(() => { cleanup(); vi.clearAllMocks(); applyLanguage("ja") })

const props = { title: "案件の学びのまとめ", prompt: "/project-knowledge" }

describe("共通スキルランチャー", () => {
  it("既存の起動文を維持し、入力がある時だけ後続に加える", () => {
    expect(composeBasicPrompt("/dd:prep 既定の指示", "")).toBe("/dd:prep 既定の指示")
    expect(composeBasicPrompt("/dd:prep 既定の指示", "  追加の依頼  ")).toBe("/dd:prep 既定の指示 追加の依頼")
    expect(composeBasicPrompt("/project-knowledge", "  ")).toBe("/project-knowledge")
  })

  it("依頼も資料も空で開始でき、右ツリーを開いて入力欄へフォーカスする", () => {
    const onSubmit = vi.fn()
    render(<LauncherFocusProvider active><BasicLauncher {...props} onSubmit={onSubmit} /></LauncherFocusProvider>)
    expect(openTree).toHaveBeenCalled()
    expect(document.activeElement).toBe(screen.getByRole("textbox"))
    expect(screen.getByText(/📎 ボタンで追加/)).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "開始する" }))
    expect(onSubmit).toHaveBeenCalledWith("/project-knowledge")
  })

  it("選択パスをチップで示し、外すと右ツリー側を切り替える", () => {
    selectedPaths = ["/project/2_Data/report.md"]
    render(<BasicLauncher {...props} onSubmit={vi.fn()} />)
    expect(screen.getByText("report.md")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: /report.md を選択から外す/ }))
    expect(toggle).toHaveBeenCalledWith("/project/2_Data/report.md")
  })

  it("Plugin の文言は原文のまま、共通文言だけ UI 言語に従う", () => {
    applyLanguage("en")
    render(<BasicLauncher title="生の題名" prompt="/dd:prep" question="生の質問" placeholder="生の入力例" onSubmit={vi.fn()} />)
    expect(screen.getByText("生の題名")).toBeTruthy()
    expect(screen.getByText("生の質問")).toBeTruthy()
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toBe("生の入力例")
    expect(screen.getByRole("button", { name: "Start" })).toBeTruthy()
    expect(screen.getByText("Reference materials")).toBeTruthy()
  })

  it("送信済みなら同じカードから再度開始できない", () => {
    const onSubmit = vi.fn()
    render(<BasicLauncher {...props} fired onSubmit={onSubmit} />)
    fireEvent.click(screen.getByRole("button", { name: "送信済み" }))
    expect(onSubmit).not.toHaveBeenCalled()
  })
})
