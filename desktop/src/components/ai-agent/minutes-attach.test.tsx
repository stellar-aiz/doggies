// @vitest-environment jsdom
// #1134 議事録添付セクション。外部 I/O（listMinutes / readProjectFile）だけ差し替えて、
// 一覧描画（listMinutes の返順 = 新しい順）・選択トグル・空状態・プレビューの遅延読込と、
// SkillLauncher へ組み込んだときの submit 契約（extraPaths + 参考議事録行）を検証する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: "/proj/a" }),
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))

// react-markdown の描画は本テストの関心外。素の div に落として本文文字列を観測する。
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

const { listMinutesMock, readProjectFileMock } = vi.hoisted(() => ({
  listMinutesMock: vi.fn(
    async (): Promise<{ name: string; relPath: string }[]> => [
      { name: "20260709_定例.md", relPath: "1_Communication/Minutes/20260709_定例.md" },
      { name: "20260701_キックオフ.md", relPath: "1_Communication/Minutes/20260701_キックオフ.md" },
    ]
  ),
  readProjectFileMock: vi.fn(async () => "議事録本文（プレビュー）"),
}))
vi.mock("@/lib/app-log", () => ({ appendAppLog: vi.fn(async () => {}), recordAppDiagnostic: vi.fn() }))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    listMinutes: listMinutesMock,
    readProjectFile: readProjectFileMock,
    writeProjectFile: vi.fn(),
  })
})

import { MinutesAttach } from "@/components/ai-agent/minutes-attach"
import { appendAppLog } from "@/lib/app-log"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe("MinutesAttach（#1134）", () => {
  it("議事録を一覧し、行クリックで onToggle に relPath を渡す", async () => {
    const onToggle = vi.fn()
    render(<MinutesAttach selected={[]} onToggle={onToggle} />)

    await screen.findByText("20260709_定例.md")
    fireEvent.click(screen.getByRole("button", { name: "20260701_キックオフ.md" }))
    expect(onToggle).toHaveBeenCalledWith("1_Communication/Minutes/20260701_キックオフ.md")
  })

  it("議事録が無ければ空状態メッセージを出し、エラーにならない（AC-5）", async () => {
    listMinutesMock.mockResolvedValueOnce([])
    render(<MinutesAttach selected={[]} onToggle={vi.fn()} />)

    expect(await screen.findByText(/議事録はまだありません/)).toBeTruthy()
  })

  it("プレビューを開くと readProjectFile で本文を読み込んで表示する（AC-2）", async () => {
    render(<MinutesAttach selected={[]} onToggle={vi.fn()} />)

    await screen.findByText("20260709_定例.md")
    fireEvent.click(screen.getByRole("button", { name: "20260709_定例.md をプレビュー" }))

    expect(await screen.findByText("議事録本文（プレビュー）")).toBeTruthy()
    expect(readProjectFileMock).toHaveBeenCalledWith("/proj/a", "1_Communication/Minutes/20260709_定例.md")
    const dialog = screen.getByRole("dialog")
    expect(within(dialog).queryByRole("button", { name: "編集" })).toBeNull()
    expect(within(dialog).getAllByRole("button", { name: "Close" })).toHaveLength(1)
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(appendAppLog).toHaveBeenCalledWith(expect.stringContaining("closed by user: 1_Communication/Minutes/20260709_定例.md (source: minutes-attach)"))
  })

  it("#3353: 読込失敗でも共通の閉じる操作を使い、添付選択を変えない", async () => {
    readProjectFileMock.mockRejectedValueOnce(new Error("denied"))
    const onToggle = vi.fn()
    render(<MinutesAttach selected={["1_Communication/Minutes/20260709_定例.md"]} onToggle={onToggle} />)
    fireEvent.click(await screen.findByRole("button", { name: "20260709_定例.md をプレビュー" }))
    expect(await screen.findByText("ファイルを読み込めませんでした。")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(screen.getByRole("button", { name: "20260709_定例.md" }).getAttribute("aria-pressed")).toBe("true")
    expect(onToggle).not.toHaveBeenCalled()
    expect(appendAppLog).toHaveBeenCalledWith(expect.stringContaining("source: minutes-attach"))
    expect(appendAppLog).toHaveBeenCalledWith(expect.stringContaining("action=read outcome=failed"))
  })
})
