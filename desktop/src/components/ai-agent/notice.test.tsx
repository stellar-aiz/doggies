// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { Notice } from "./notice"

afterEach(cleanup)

describe("Notice", () => {
  it("背景・枠・アイコンを付けず、赤字で本文を出す（#3642）", () => {
    const { container } = render(<Notice><ul><li>一</li><li>二</li></ul></Notice>)
    const root = container.firstElementChild as HTMLElement
    expect(root.className).toContain("text-destructive")
    expect(root.className).not.toMatch(/\b(?:border|bg-|rounded)/)
    expect(root.querySelector("svg")).toBeNull()
    expect(root.querySelectorAll("li")).toHaveLength(2)
  })

  it("role は渡したときだけ付く", () => {
    render(<><Notice>既定</Notice><Notice role="alert">読み上げ</Notice></>)
    expect(screen.getAllByRole("alert")).toHaveLength(1)
    expect(screen.getByRole("alert").textContent).toBe("読み上げ")
  })
})
