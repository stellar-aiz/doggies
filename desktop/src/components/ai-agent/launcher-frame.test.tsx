// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { Presentation } from "lucide-react"
import { LauncherFrame } from "./launcher-frame"

afterEach(cleanup)

const base = { icon: Presentation, title: "題名", action: "実行する", onSubmit: () => {} }

describe("LauncherFrame", () => {
  it("見出し・説明・本文・送信ボタンを出し、押すと onSubmit を呼ぶ", () => {
    const onSubmit = vi.fn()
    render(<LauncherFrame {...base} description="説明" onSubmit={onSubmit}>本文</LauncherFrame>)
    expect(screen.getByText("題名")).toBeTruthy()
    expect(screen.getByText("説明")).toBeTruthy()
    expect(screen.getByText("本文")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "実行する" }))
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })

  it("disabled のときは押せず、理由は渡されたときだけ灰色で出る", () => {
    const { rerender } = render(<LauncherFrame {...base} disabled>本文</LauncherFrame>)
    expect((screen.getByRole("button") as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByText("入力してください")).toBeNull()
    rerender(<LauncherFrame {...base} disabled reason="入力してください">本文</LauncherFrame>)
    expect(screen.getByText("入力してください").className).toContain("text-muted-foreground")
  })

  it("送信済みなら「送信済み」になり押せない", () => {
    render(<LauncherFrame {...base} fired>本文</LauncherFrame>)
    const button = screen.getByRole("button", { name: "送信済み" }) as HTMLButtonElement
    expect(button.disabled).toBe(true)
  })
})
