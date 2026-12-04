// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render } from "@testing-library/react"
import { useStopOnEscape } from "./use-stop-on-escape"

afterEach(cleanup)

function Shortcut({ active, runKey, stop }: { active: boolean; runKey: string; stop: () => void }) {
  useStopOnEscape(active, stop, runKey)
  return <button>別の画面要素</button>
}

async function escape(target: Window | Element = window, options: Record<string, unknown> = {}) {
  await act(async () => {
    fireEvent.keyDown(target, { key: "Escape", ...options })
    await Promise.resolve()
  })
}

it("stops the active turn once even with focus outside the composer, then allows the next turn", async () => {
  const stop = vi.fn()
  const view = render(<Shortcut active runKey="turn-1" stop={stop} />)
  await escape(view.getByRole("button"))
  await escape(view.getByRole("button"))
  expect(stop).toHaveBeenCalledTimes(1)
  view.rerender(<Shortcut active runKey="turn-2" stop={stop} />)
  await escape()
  expect(stop).toHaveBeenCalledTimes(2)
  view.rerender(<Shortcut active={false} runKey="turn-2" stop={stop} />)
  await escape()
  expect(stop).toHaveBeenCalledTimes(2)
})

it("leaves Escape to dialogs, IME, modifiers and an existing resize gesture", async () => {
  const stop = vi.fn()
  render(<Shortcut active runKey="turn" stop={stop} />)
  const dialog = document.createElement("div")
  dialog.dataset.slot = "dialog-content"
  dialog.dataset.state = "open"
  document.body.append(dialog)
  await escape()
  dialog.remove()
  fireEvent.compositionStart(window)
  await escape()
  fireEvent.compositionEnd(window)
  await escape()
  await escape(window, { ctrlKey: true })
  await escape(window, { repeat: true })
  await new Promise((resolve) => setTimeout(resolve, 60))
  const cancelResize = (event: KeyboardEvent) => event.preventDefault()
  window.addEventListener("keydown", cancelResize)
  await escape()
  window.removeEventListener("keydown", cancelResize)
  expect(stop).not.toHaveBeenCalled()
})
