// @vitest-environment jsdom
// #3079: ドーベルマンのタブの共有メモリ一覧。ホームには文書カードと同じ形の入口だけを置き（Issue #361）、押すと別の面に開く（Issue #329）。path を見せない。
// 保存・削除は読んだ版つきで共通の保存処理へ渡し、拒否理由を利用者の言葉で出す。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

const memory = vi.hoisted(() => ({ list: vi.fn(), read: vi.fn(), write: vi.fn(), remove: vi.fn() }))
vi.mock("@/lib/project-memory", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/project-memory")>(),
  listProjectMemories: memory.list,
  readProjectMemory: memory.read,
  writeProjectMemory: memory.write,
  deleteProjectMemory: memory.remove,
}))

import { ProjectMemoryError } from "@/lib/project-memory"
import { ProjectMemorySection } from "@/components/ai-agent/project-memory-section"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

// 入口は文書カードと同じ形で、名前の下に 1 行を添える（Issue #361）。アクセシブルネームは「記憶」で始まる。
const CARD = { name: /^記憶/ }

const ENTRIES = [
  { path: "people/yamada.md", description: "山田部長への報告は結論から", updatedAt: "2026-11-01T00:00:00+00:00" },
  { path: "report-unit.md", description: "報告金額の単位は百万円", updatedAt: "2026-11-02T00:00:00+00:00" },
  { path: "sales-definition.md", description: "売上定義", updatedAt: "2026-11-03T00:00:00+00:00" },
]

async function openFirst() {
  memory.list.mockResolvedValue(ENTRIES)
  memory.read.mockResolvedValue({ text: "---\ndescription: 山田部長への報告は結論から\nsensitive: true\n---\n本文", version: "v1" })
  render(<ProjectMemorySection projectDir="C:/p" />)
  fireEvent.click(await screen.findByRole("button", CARD))
  fireEvent.click(await screen.findByRole("button", { name: /山田部長への報告は結論から/ }))
  await screen.findByRole("button", { name: "編集" })
}

describe("ProjectMemorySection（#3079）", () => {
  it("[AC-1・Issue #329 AC-3] カードを押すまでは読み込まず、押すと別の面に説明と更新日時だけを並べる（path は出さない）", async () => {
    memory.list.mockResolvedValue(ENTRIES)
    render(<ProjectMemorySection projectDir="C:/p" />)
    const open = await screen.findByRole("button", CARD)
    expect(open.textContent).toBe("記憶AI が覚えていること")
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(screen.queryByText("売上定義")).toBeNull()
    expect(memory.list).not.toHaveBeenCalled()
    fireEvent.click(open)
    const dialog = await screen.findByRole("dialog", { name: "記憶" })
    await within(dialog).findByText("売上定義")
    for (const entry of ENTRIES) expect(within(dialog).getByText(entry.description)).toBeTruthy()
    expect(within(dialog).getByText(new Date(ENTRIES[0].updatedAt).toLocaleString("ja-JP"))).toBeTruthy()
    expect(dialog.textContent).not.toMatch(/\.md|\.doggies|people\//)
  })

  it("[AC-2] 0 件でも入口と空の表示を残す", async () => {
    memory.list.mockResolvedValue([])
    const { container } = render(<ProjectMemorySection projectDir="C:/p" />)
    fireEvent.click(screen.getByRole("button", CARD))
    await screen.findByText("記憶はありません")
    expect(container.textContent).toContain("記憶")
  })

  it.each([
    ["error", "記憶を読み込めませんでした（invalid_encoding）"],
    ["missing", "この記憶は見つかりません。閉じて一覧を更新してください。"],
  ])("読み込みの %s を区別する", async (kind, message) => {
    memory.list.mockResolvedValue(ENTRIES)
    if (kind === "error") memory.read.mockRejectedValue(new ProjectMemoryError("invalid_encoding"))
    else memory.read.mockResolvedValue({ text: "", version: "missing" })
    render(<ProjectMemorySection projectDir="C:/p" />)
    fireEvent.click(await screen.findByRole("button", CARD))
    fireEvent.click(await screen.findByRole("button", { name: /山田部長への報告は結論から/ }))
    expect(await screen.findByText(message)).toBeTruthy()
  })

  it("[AC-7] 旧配置が残る project は移行が必要な旨だけを出し、操作を出さない", async () => {
    memory.list.mockRejectedValue(new ProjectMemoryError("migration_required"))
    render(<ProjectMemorySection projectDir="C:/p" />)
    fireEvent.click(screen.getByRole("button", CARD))
    expect(await screen.findByText("記憶の保存場所の移行が必要なため、記憶を表示できません。")).toBeTruthy()
    expect(screen.getAllByRole("button")).toHaveLength(1)
  })

  it("[AC-3] 直して保存すると読んだ版つきで書き、閉じると一覧を読み直す", async () => {
    await openFirst()
    memory.write.mockResolvedValue("v2")
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "直した本文" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await waitFor(() => expect(memory.write).toHaveBeenCalledWith(expect.any(String), "C:/p", "people/yamada.md", "v1", "直した本文"))
    expect(await screen.findByText("保存しました")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(memory.list).toHaveBeenCalledTimes(2))
  })

  it.each([
    ["conflict", "編集中に記憶が変更されたため保存できません。下書きは残っています。"],
    ["metadata_preservation_required", "冒頭の設定（--- で囲まれた部分）にある既存の項目は消したり変えたりできません。説明（description）と本文は直せます。"],
    ["unexpected_reason", "記憶を更新できませんでした（unexpected_reason）"],
  ])("[AC-4/AC-6] 保存が %s で拒否されたら理由を利用者の言葉で出し、下書きを残す", async (reason, message) => {
    await openFirst()
    memory.write.mockRejectedValue(new ProjectMemoryError(reason))
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "sensitive 行を消した" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    expect(await screen.findByText((_, node) => node?.tagName === "P" && !!node.textContent?.endsWith(message))).toBeTruthy()
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("sensitive 行を消した")
  })

  it("[AC-5] 削除は元に戻せない旨を確かめてから読んだ版つきで消す。キャンセルでは消さない", async () => {
    await openFirst()
    memory.remove.mockResolvedValue(undefined)
    fireEvent.click(screen.getByRole("button", { name: "この記憶を削除" }))
    expect(screen.getByText("削除した記憶は元に戻せません。")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "キャンセル" }))
    expect(memory.remove).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole("button", { name: "この記憶を削除" }))
    fireEvent.click(screen.getByRole("button", { name: "削除する" }))
    await waitFor(() => expect(memory.remove).toHaveBeenCalledWith(expect.any(String), "C:/p", "people/yamada.md", "v1"))
    await waitFor(() => expect(memory.list).toHaveBeenCalledTimes(2))
  })
})

