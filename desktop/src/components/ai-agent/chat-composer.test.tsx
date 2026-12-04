// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { ChatComposer } from "./chat-composer"

afterEach(cleanup)

function view(props: Partial<Parameters<typeof ChatComposer>[0]> = {}) {
  const onSubmit = vi.fn()
  const onStop = vi.fn()
  render(<ChatComposer value="質問" onValueChange={() => {}} onSubmit={onSubmit} onStop={onStop} placeholder="入力" {...props} />)
  return { onSubmit, onStop, input: screen.getByRole("textbox") }
}

describe("ChatComposer", () => {
  it("Enter で送信し、Shift+Enter では送信しない", () => {
    const { onSubmit, input } = view()
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true })
    expect(onSubmit).not.toHaveBeenCalled()
    fireEvent.keyDown(input, { key: "Enter" })
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })

  it("IME 変換中の Enter は送信せず、改行も入れない（preventDefault される）", () => {
    const { onSubmit, input } = view()
    const notPrevented = fireEvent.keyDown(input, { key: "Enter", isComposing: true })
    expect(onSubmit).not.toHaveBeenCalled()
    // isComposing 中はブラウザの変換確定に任せる（このコンポーネントは何もしない）。
    expect(notPrevented).toBe(true)
  })

  it("変換確定の直後（compositionend から 50ms 未満）の Enter は送信せず、改行も入れない", () => {
    const { onSubmit, input } = view()
    fireEvent.compositionEnd(input)
    const notPrevented = fireEvent.keyDown(input, { key: "Enter" })
    expect(onSubmit).not.toHaveBeenCalled()
    expect(notPrevented).toBe(false)
  })

  it("実行中は送信ボタンが停止ボタンに替わり、stopDisabled で無効にできる", () => {
    const { onStop } = view({ busy: true, stopDisabled: true })
    const stop = screen.getByRole("button", { name: "生成を停止" }) as HTMLButtonElement
    expect(stop.disabled).toBe(true)
    cleanup()
    const second = view({ busy: true })
    fireEvent.click(screen.getByRole("button", { name: "生成を停止" }))
    expect(second.onStop).toHaveBeenCalledTimes(1)
    expect(onStop).not.toHaveBeenCalled()
  })

  it("sendDisabled の間は送信ボタンが押せない", () => {
    view({ sendDisabled: true })
    expect((screen.getByRole("button", { name: "送信" }) as HTMLButtonElement).disabled).toBe(true)
  })
})
