// @vitest-environment jsdom
// #2579: bind 承認ダイアログの固定文言が英語表示で英語になる（辞書に無く、補間も効いていなかった）。
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { applyLanguage } from "@/lib/i18n"
import { BindApproveDialog } from "@/components/ai-agent/bind-approve-dialog"

beforeEach(() => applyLanguage("en"))
afterEach(() => {
  applyLanguage("ja")
  cleanup()
})

describe("BindApproveDialog の英語表示（#2579）", () => {
  it("AC-8: 固定文言が英語で、実際の場所が補間される", () => {
    render(<BindApproveDialog projectDir="/p" pending={["/a"]} pendingResolved={["/real/a"]} onApprove={async () => {}} onClose={() => {}} />)
    expect(screen.getByText("Open this folder to the Work Support AI?")).toBeTruthy()
    expect(screen.getByTestId("bind-resolved").textContent).toBe("Actual location: /real/a")
    expect(screen.getByRole("button", { name: "Not now" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "Approve" })).toBeTruthy()
    expect(document.body.textContent).not.toMatch(/このフォルダ|承認する|今はしない/)
  })
})
