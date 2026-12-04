// @vitest-environment jsdom
// #1296 選択パスの添付チップ列。パスごとのピル描画（basename 表示 + title=フルパス）、
// ✕ ボタンの onRemove 呼び出し、removeLabel による aria-label の動詞差し替えを検証する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { SelectedPathChips } from "@/components/ai-agent/selected-path-chips"

afterEach(cleanup)

describe("SelectedPathChips", () => {
  it("パスごとにピルを描画し、basename を表示して title にフルパスを残す", () => {
    render(
      <SelectedPathChips
        paths={["2_Data/sales.xlsx", "1_Communication/Minutes/20260701.md"]}
        onRemove={vi.fn()}
      />
    )
    expect(screen.getByText("sales.xlsx")).toBeTruthy()
    expect(screen.getByText("20260701.md")).toBeTruthy()
    expect(screen.getByTitle("2_Data/sales.xlsx")).toBeTruthy()
  })

  it("✕ ボタンで onRemove(path) が呼ばれる（既定の aria-label は「選択から外す」）", () => {
    const onRemove = vi.fn()
    render(<SelectedPathChips paths={["2_Data/sales.xlsx"]} onRemove={onRemove} />)
    fireEvent.click(screen.getByRole("button", { name: "sales.xlsx を選択から外す" }))
    expect(onRemove).toHaveBeenCalledWith("2_Data/sales.xlsx")
  })

  it("removeLabel で aria-label の動詞を差し替えられる（コンポーザーの「添付から外す」）", () => {
    render(
      <SelectedPathChips paths={["a/b.md"]} onRemove={vi.fn()} removeLabel="添付から外す" />
    )
    expect(screen.getByRole("button", { name: "b.md を添付から外す" })).toBeTruthy()
  })
})
