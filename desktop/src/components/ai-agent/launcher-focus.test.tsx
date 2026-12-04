// @vitest-environment jsdom
// ランチャーのフォーカス契約（#1925）を、カードから独立して固定する。
// カード側は「どこへ・いつ移してよいか」を ref と ready で宣言するだけでよく、パネルは
// 「あなたが今アクティブなランチャーです」の 1 ビットしか渡さない、という形を検証する。
import { useState } from "react"
import { afterEach, describe, expect, it } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { LauncherFocusProvider, useLauncherFocus } from "@/components/ai-agent/launcher-focus"

afterEach(cleanup)

// 非同期に候補が届くカードの縮図。ready が false の間は移す先が確定していない。
function Card({ ready }: { ready: boolean }) {
  const focusRef = useLauncherFocus<HTMLInputElement>(ready)
  return (
    <div>
      <button type="button">前に置かれた別のボタン</button>
      {ready && <input ref={focusRef} aria-label="最初の入力" />}
    </div>
  )
}

describe("ランチャーのフォーカス契約（#1925）", () => {
  it("アクティブなランチャーの宣言先へ移す", () => {
    render(
      <LauncherFocusProvider active>
        <Card ready />
      </LauncherFocusProvider>
    )
    expect(document.activeElement).toBe(screen.getByLabelText("最初の入力"))
  })

  it("アクティブでなければ移さない（応答終了で戻る入力欄からフォーカスを奪わない）", () => {
    render(
      <LauncherFocusProvider active={false}>
        <Card ready />
      </LauncherFocusProvider>
    )
    expect(document.activeElement).toBe(document.body)
  })

  it("候補の到着を待つ（ready になってから移す）", () => {
    const { rerender } = render(
      <LauncherFocusProvider active>
        <Card ready={false} />
      </LauncherFocusProvider>
    )
    expect(document.activeElement).toBe(document.body)
    rerender(
      <LauncherFocusProvider active>
        <Card ready />
      </LauncherFocusProvider>
    )
    expect(document.activeElement).toBe(screen.getByLabelText("最初の入力"))
  })

  it("移すのは 1 度だけ（入力中に再描画されてもフォーカスを引き戻さない）", async () => {
    const user = userEvent.setup()
    render(
      <LauncherFocusProvider active>
        <Card ready />
      </LauncherFocusProvider>
    )
    const other = screen.getByRole("button", { name: "前に置かれた別のボタン" })
    await user.click(other)
    expect(document.activeElement).toBe(other)
    // 再描画のたびに移し直すなら、ここでフォーカスが入力欄へ戻ってしまう。
    await user.click(other)
    expect(document.activeElement).toBe(other)
  })
})

// 宣言していないカードは何も起きない（目印の付け忘れで変な場所へ飛ぶことがない）。
function SilentCard() {
  return <button type="button">宣言しないカード</button>
}

describe("宣言しないカード（#1925）", () => {
  it("アクティブでもフォーカスは動かない", () => {
    render(
      <LauncherFocusProvider active>
        <SilentCard />
      </LauncherFocusProvider>
    )
    expect(document.activeElement).toBe(document.body)
  })
})

// state を持つカードでも、宣言が 1 度きりであることは変わらない。
function StatefulCard() {
  const [text, setText] = useState("")
  const focusRef = useLauncherFocus<HTMLInputElement>()
  return <input ref={focusRef} aria-label="入力" value={text} onChange={(e) => setText(e.target.value)} />
}

describe("入力による再描画（#1925）", () => {
  it("入力しても宣言先を掴み直さない", async () => {
    const user = userEvent.setup()
    render(
      <LauncherFocusProvider active>
        <StatefulCard />
      </LauncherFocusProvider>
    )
    const input = screen.getByLabelText("入力")
    expect(document.activeElement).toBe(input)
    await user.type(input, "あいう")
    expect((input as HTMLInputElement).value).toBe("あいう")
  })
})
