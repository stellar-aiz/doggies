// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { ContextMeter } from "./context-meter"

afterEach(cleanup)

const indicator = (container: HTMLElement) =>
  container.querySelector<HTMLElement>('[data-slot="progress-indicator"]')

describe("ContextMeter（#136）", () => {
  it("割合は整数に丸めて出し、その分だけバーを塗る", () => {
    const { container } = render(<ContextMeter usage={{ percentage: 86.4 }} />)
    expect(screen.getByText("文脈 86%")).toBeTruthy()
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("86")
    expect(indicator(container)?.style.transform).toBe("translateX(-14%)")
  })

  it("不明なら「文脈 不明」と空のバー", () => {
    const { container } = render(<ContextMeter usage={{ percentage: null }} />)
    expect(screen.getByText("文脈 不明")).toBeTruthy()
    expect(indicator(container)?.style.transform).toBe("translateX(-100%)")
  })

  it("値がまだ無ければ何も描かない", () => {
    const { container } = render(<ContextMeter usage={null} />)
    expect(container.innerHTML).toBe("")
  })
})
