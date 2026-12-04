// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { ChatRow } from "./chat-list"

afterEach(cleanup)

describe("ChatRow", () => {
  it("選択中の行は aria-current を持ち、押すと onSelect を呼ぶ。title 属性で全文が読める", () => {
    const onSelect = vi.fn()
    render(<ChatRow title="長い会話の名前" selected onSelect={onSelect} />)
    const button = screen.getByRole("button", { name: "長い会話の名前" })
    expect(button.getAttribute("aria-current")).toBe("page")
    expect(button.getAttribute("title")).toBe("長い会話の名前")
    fireEvent.click(button)
    expect(onSelect).toHaveBeenCalledTimes(1)
  })

  it("メニューを渡した行だけ … ボタンを持つ", () => {
    const { rerender } = render(<ChatRow title="会話" selected={false} onSelect={() => {}} />)
    expect(screen.queryByRole("button", { name: "会話のメニュー" })).toBeNull()
    rerender(<ChatRow title="会話" selected={false} onSelect={() => {}} menu={{ items: () => null }} />)
    expect(screen.getByRole("button", { name: "会話のメニュー" })).toBeTruthy()
  })

  it("開閉を画面が持つとき、open の値で … メニューが開く", () => {
    render(<ChatRow title="会話" selected={false} onSelect={() => {}} menu={{ open: "dropdown", onOpenChange: () => {}, items: (Item) => <Item>会話を終了</Item> }} />)
    expect(screen.getByRole("menuitem", { name: "会話を終了" })).toBeTruthy()
  })
})
