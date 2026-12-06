// @vitest-environment jsdom
// 標準の整理ルールを置くダイアログ（#9）: 置く対象と内容の確認、キャンセル、置いた結果、置かなかった理由、英語表示。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react"
import { applyLanguage } from "@/lib/i18n"
import type { DobermanMaintenanceInitReport, DobermanSniffTarget } from "@/lib/doberman"
import { DobermanMaintenanceInitDialog } from "./doberman-maintenance-init-dialog"

const mock = vi.hoisted(() => ({
  plan: null as unknown as DobermanMaintenanceInitReport,
  apply: null as unknown as DobermanMaintenanceInitReport,
  applied: [] as DobermanSniffTarget[][],
  checked: [] as DobermanSniffTarget[][],
}))
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  runDobermanMaintenanceInitPlan: async ({ targets }: { targets: DobermanSniffTarget[] }) => {
    mock.checked.push(targets)
    return structuredClone(mock.plan)
  },
  runDobermanMaintenanceInitApply: async ({ targets }: { targets: DobermanSniffTarget[] }) => {
    mock.applied.push(targets)
    return structuredClone(mock.apply)
  },
}))

const path = (target: string) => `.doggies/maintenance/${target}/MAINTENANCE.md`
const REFERENCE = { name: "Reference", description: "参考資料（業界レポートなど）" }

beforeEach(() => {
  mock.plan = {
    dry_run: true,
    planned: [
      { target: "work", path: path("work"), organize: "month", folders: [] },
      { target: "data", path: path("data"), organize: "month", folders: [REFERENCE] },
    ],
    placed: [],
    skipped: [{ target: "minutes", reason: "exists", path: path("minutes") }],
    reason: null,
  }
  mock.apply = {
    dry_run: false,
    planned: [],
    placed: [{ target: "work", path: path("work") }],
    skipped: [{ target: "data", reason: "io_error", path: path("data") }],
    reason: null,
  }
  mock.applied = []
  mock.checked = []
  applyLanguage("ja")
})
afterEach(() => {
  cleanup()
  applyLanguage("ja")
})

const ROW_TARGETS: DobermanSniffTarget[] = ["minutes", "work", "data"]

const mount = (onClose = vi.fn(), onApplied = vi.fn(), targets = ROW_TARGETS) => {
  render(<DobermanMaintenanceInitDialog projectDir="/project" targets={targets} onClose={onClose} onApplied={onApplied} />)
  return { onClose, onApplied }
}

describe("標準の整理ルールを置くダイアログ（#9）", () => {
  it("AC-9: 置く対象と内容、データは直置きのファイルだけで資料フォルダを動かさないことを示す", async () => {
    mount()
    const list = await screen.findByRole("list", { name: "置く対象" })
    const items = within(list).getAllByRole("listitem").filter(item => item.parentElement === list)
    expect(items.map(item => within(item).getAllByText(/./)[0].textContent)).toEqual(["作業", "データ"])
    expect(within(items[0]).getByText("今と同じく、日付の年月のフォルダで整理します。")).toBeTruthy()
    expect(within(items[1]).getByText("これから直置きされるファイルを年月のフォルダの下にしまい、参考資料は Reference に分けます。今ある資料フォルダは動かしません。")).toBeTruthy()
    expect(within(items[1]).getByText("Reference")).toBeTruthy()
    expect(within(items[1]).getByText(path("data"))).toBeTruthy()
  })

  it("AC-9: 下見は行が渡した対象だけを調べる", async () => {
    mount(vi.fn(), vi.fn(), ["minutes"])
    await screen.findByRole("list", { name: "置く対象" })
    expect(mock.checked).toEqual([["minutes"]])
  })

  it("AC-9: キャンセルすると何も置かずに閉じる", async () => {
    const { onClose, onApplied } = mount()
    await screen.findByRole("list", { name: "置く対象" })
    fireEvent.click(screen.getByRole("button", { name: "キャンセル" }))
    expect(onClose).toHaveBeenCalled()
    expect(mock.applied).toEqual([])
    expect(onApplied).not.toHaveBeenCalled()
  })

  it("AC-9: 置くと、確かめた対象だけを渡し、置いた対象と置けなかった対象を結果に出す", async () => {
    const { onApplied } = mount()
    await screen.findByRole("list", { name: "置く対象" })
    fireEvent.click(screen.getByRole("button", { name: "置く" }))
    expect(await screen.findByRole("dialog", { name: "整理ルールを置いた結果" })).toBeTruthy()
    expect(mock.applied).toEqual([["work", "data"]])
    expect(screen.getByText(`作業: ${path("work")}`)).toBeTruthy()
    expect(within(screen.getByRole("alert")).getByText("データ: 読み書きできませんでした")).toBeTruthy()
    expect(onApplied).toHaveBeenCalledTimes(1)
  })

  it("ロックが取れなければ、その旨を出す", async () => {
    mock.apply = { dry_run: false, planned: [], placed: [], skipped: [], reason: "lock_busy" }
    mount()
    await screen.findByRole("list", { name: "置く対象" })
    fireEvent.click(screen.getByRole("button", { name: "置く" }))
    expect(await screen.findByText("別の書き込みが進行中です。少し待ってやり直してください。")).toBeTruthy()
  })

  it("置ける対象が無ければ、その旨だけを出して「置く」を出さない", async () => {
    mock.plan = { dry_run: true, planned: [], placed: [], skipped: [{ target: "data", reason: "exists", path: path("data") }], reason: null }
    mount()
    expect(await screen.findByText("標準のルールを置ける対象はありません。")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "置く" })).toBeNull()
  })

  it("英語表示", async () => {
    applyLanguage("en")
    mount()
    expect(await screen.findByRole("dialog", { name: "Add the standard organizing rules" })).toBeTruthy()
    expect(await screen.findByText("Keeps organizing into year-month folders by date, as now.")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Add" })).toBeTruthy()
  })
})
