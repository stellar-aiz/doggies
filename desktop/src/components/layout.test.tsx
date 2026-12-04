import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest"

vi.mock("@/components/app-sidebar", async () => {
  const { useSidebar } = await vi.importActual<typeof import("@/components/ui/sidebar")>(
    "@/components/ui/sidebar"
  )
  return {
    AppSidebar: () => {
      const { toggleSidebar } = useSidebar()
      return <button onClick={toggleSidebar}>collapse sidebar</button>
    },
  }
})

// 選択中の案件（#3467 の取り込みボタンの出し分けを確かめるため、テストごとに差し替える）。
const workspace = vi.hoisted(() => ({
  projects: [] as Array<{ path: string; name: string; missing?: boolean }>,
  projectPath: null as string | null,
}))
const roster = vi.hoisted(() => ({ run: vi.fn(), remembered: vi.fn() }))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({ projects: workspace.projects }),
}))
vi.mock("@/hooks/useWorkspaceFocus", () => ({
  useWorkspaceFocus: () => ({ projectPath: workspace.projectPath, selectProject: vi.fn(), focus: vi.fn() }),
}))
vi.mock("@/lib/roster", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/roster")>(),
  runRosterImport: roster.run,
  rememberedRosterDir: roster.remembered,
}))
vi.mock("@/components/project-tree", () => ({ ProjectTree: () => null }))
vi.mock("@/components/project-missing-notice", () => ({ ProjectMissingNotice: () => null }))

import { Layout as LayoutRaw } from "./layout"
const Layout = (props: import("react").ComponentProps<typeof LayoutRaw>) => <PaneLayoutProvider><LayoutRaw {...props} /></PaneLayoutProvider>

beforeAll(() => {
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })
})

afterEach(() => {
  cleanup()
  workspace.projects = []
  workspace.projectPath = null
  roster.run.mockReset()
  roster.remembered.mockReset()
})

describe("Layout sidebar toggle（#1920）", () => {
  it("展開中はmain headerから隠し、折りたたみ中だけ表示する", () => {
    const view = render(<Layout title="プロジェクト">content</Layout>)
    const mainHeader = view.container.querySelector("header")
    expect(mainHeader).not.toBeNull()
    expect(within(mainHeader as HTMLElement).queryByRole("button", { name: "サイドバーを切り替える" })).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "collapse sidebar" }))
    const trigger = within(mainHeader as HTMLElement).getByRole("button", { name: "サイドバーを切り替える" })
    // #1994: 折りたたみ中は「開く」操作なので無印（キャレット付きは別トークン）。
    expect(trigger.querySelector("svg")?.classList.contains("lucide-panel-left")).toBe(true)

    fireEvent.click(trigger)
    expect(within(mainHeader as HTMLElement).queryByRole("button", { name: "サイドバーを切り替える" })).toBeNull()
  })
})

describe("中央ヘッダーの「名簿を取り込む」（#3467 → #3621）", () => {
  const A = { path: "/p/a", name: "案件A" }
  const B = { path: "/p/b", name: "案件B" }
  const header = (view: ReturnType<typeof render>) => view.container.querySelector("header") as HTMLElement
  const importButton = (view: ReturnType<typeof render>) => within(header(view)).queryByRole("button", { name: "名簿を取り込む" })

  it("[AC-1] 案件を選んでいなければ出さず、選んでいれば出す", () => {
    const empty = render(<Layout title="プロジェクト">content</Layout>)
    expect(importButton(empty)).toBeNull()
    empty.unmount()

    workspace.projects = [A]
    workspace.projectPath = A.path
    const selected = render(<Layout title="プロジェクト">content</Layout>)
    expect(importButton(selected)).not.toBeNull()
  })

  it("[AC-7] フォルダが見つからない（missing）案件では出さない", () => {
    workspace.projects = [{ ...A, missing: true }]
    workspace.projectPath = A.path
    const view = render(<Layout title="プロジェクト">content</Layout>)
    expect(importButton(view)).toBeNull()
  })

  it("[AC-5] 押すと選択中の案件を対象に名簿を読み、案件を切り替えて開き直すとその案件を対象に読む", async () => {
    roster.remembered.mockReturnValue("/portal/people")
    roster.run.mockResolvedValue({ project: "", roster_dir: "/portal/people", team_file: "0_KeyContext/team.md", result: "failed", reason: "roster_not_found" })
    workspace.projects = [A, B]
    workspace.projectPath = A.path
    const view = render(<Layout title="プロジェクト">content</Layout>)
    fireEvent.click(importButton(view) as HTMLElement)
    expect(await screen.findByRole("dialog")).toBeTruthy()
    await waitFor(() => expect(roster.run).toHaveBeenLastCalledWith(expect.any(String), A.path, "/portal/people", { dryRun: true }))
    expect(await screen.findByText("名簿が見つかりません。members.md か partners/ が入っているフォルダを選んでください。")).toBeTruthy()
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" })
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

    workspace.projectPath = B.path
    view.rerender(<Layout title="プロジェクト">content</Layout>)
    fireEvent.click(importButton(view) as HTMLElement)
    expect(await screen.findByRole("dialog")).toBeTruthy()
    await waitFor(() => expect(roster.run).toHaveBeenLastCalledWith(expect.any(String), B.path, "/portal/people", { dryRun: true }))
    expect(screen.getByText("「案件B」へ、チームの名簿から選んだ人を取り込みます。")).toBeTruthy()
  })
})
