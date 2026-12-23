import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest"

vi.mock("@/components/app-sidebar", async () => {
  const { useSidebar } = await vi.importActual<typeof import("@/components/ui/sidebar")>(
    "@/components/ui/sidebar"
  )
  return {
    AppSidebar: ({ activeProject }: { activeProject: { path: string } | null }) => {
      workspace.sidebarRender(activeProject?.path)
      const { toggleSidebar } = useSidebar()
      return <button onClick={toggleSidebar}>collapse sidebar</button>
    },
  }
})

// 選択中の案件（#3467 の取り込みボタンの出し分けを確かめるため、テストごとに差し替える）。
const workspace = vi.hoisted(() => ({
  sidebarRender: vi.fn(), selectProject: vi.fn(), focus: vi.fn(),
  projects: [] as Array<{ path: string; name: string; missing?: boolean }>,
  projectPath: null as string | null,
}))
const roster = vi.hoisted(() => ({ run: vi.fn(), remembered: vi.fn() }))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({ projects: workspace.projects }),
}))
vi.mock("@/hooks/useWorkspaceFocus", () => ({
  useWorkspaceFocus: () => ({ projectPath: workspace.projectPath, selectProject: workspace.selectProject, focus: workspace.focus }),
}))
vi.mock("@/lib/roster", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/roster")>(),
  runRosterImport: roster.run,
  rememberedRosterDir: roster.remembered,
}))
// ツリーの中身は差し替え、枠（閉じると帯を残す PaneFrame）だけを本物にする。閉じている間に読み直さないこと
// （Issue #354 の AC-10）は project-tree.test で本物のツリーを使って確かめる。
const tree = vi.hoisted(() => ({ renders: [] as Array<{ onClose: () => void }> }))
vi.mock("@/components/project-tree", async () => {
  const { PaneFrame } = await vi.importActual<typeof import("@/components/ui/pane")>("@/components/ui/pane")
  return { ProjectTree: (props: { onClose: () => void }) => { tree.renders.push(props); return <PaneFrame paneId="project-tree" /> } }
})
vi.mock("@/components/project-missing-notice", () => ({ ProjectMissingNotice: () => null }))

import { Layout as LayoutRaw } from "./layout"
const Layout = (props: import("react").ComponentProps<typeof LayoutRaw>) => <PaneLayoutProvider><LayoutRaw {...props} /></PaneLayoutProvider>

const mobile = vi.hoisted(() => ({ on: false }))
beforeAll(() => {
  window.matchMedia = vi.fn().mockImplementation(() => ({
    matches: mobile.on,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))
})

afterEach(() => {
  cleanup()
  workspace.projects = []
  workspace.projectPath = null
  tree.renders = []
  mobile.on = false
  Object.defineProperty(window, "innerWidth", { configurable: true, value: 1024 })
  roster.run.mockReset()
  roster.remembered.mockReset()
})

describe("Layout sidebar toggle（#1920 → Issue #354）", () => {
  it("中央の更新だけでは左右を描き直さず、案件変更には追随する", () => {
    workspace.projects = [{ path: "/a", name: "A" }, { path: "/b", name: "B" }]
    workspace.projectPath = "/a"
    const view = render(<Layout title="プロジェクト">first</Layout>)
    workspace.sidebarRender.mockClear()
    tree.renders = []
    view.rerender(<Layout title="プロジェクト">second</Layout>)
    expect(screen.getByText("second")).toBeTruthy()
    expect(workspace.sidebarRender).not.toHaveBeenCalled()
    expect(tree.renders).toHaveLength(0)
    workspace.projectPath = "/b"
    view.rerender(<Layout title="プロジェクト">second</Layout>)
    expect(workspace.sidebarRender.mock.calls).toEqual([["/b"]])
    expect(tree.renders).toMatchObject([{ project: { path: "/b" } }])
  })
  it("[AC-11] デスクトップ幅では、案件一覧・ツリーを閉じてもヘッダーに開く入口を出さず、帯から開く", () => {
    const view = render(<Layout title="プロジェクト">content</Layout>)
    const mainHeader = view.container.querySelector("header") as HTMLElement
    fireEvent.click(screen.getByRole("button", { name: "collapse sidebar" }))
    act(() => tree.renders.at(-1)!.onClose())
    expect(within(mainHeader).queryAllByRole("button")).toEqual([])
    // 案件一覧の帯は AppSidebar（ここでは差し替え）側の PaneFrame が描く。pane.test で確かめる。
    const treeStrip = view.container.querySelector('[data-pane-strip="project-tree"]') as HTMLElement
    expect(treeStrip.getAttribute("aria-label")).toBe("プロジェクトツリーを開く")
    fireEvent.click(treeStrip)
    expect(view.container.querySelector('[data-pane-strip="project-tree"]')).toBeNull()
  })

  it("[AC-6] モバイル幅では、閉じた案件一覧をヘッダーから開く（帯は出さない）", () => {
    mobile.on = true
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 700 })
    const view = render(<Layout title="プロジェクト">content</Layout>)
    const mainHeader = view.container.querySelector("header") as HTMLElement
    // モバイル幅の案件一覧は閉じた状態で始まり、ヘッダーから開く。
    const trigger = within(mainHeader).getByRole("button", { name: "サイドバーを切り替える" })
    // #1994: 折りたたみ中は「開く」操作なので無印（キャレット付きは別トークン）。
    expect(trigger.querySelector("svg")?.classList.contains("lucide-panel-left")).toBe(true)
    expect(view.container.querySelector("[data-pane-strip]")).toBeNull()

    fireEvent.click(trigger)
    expect(within(mainHeader).queryByRole("button", { name: "サイドバーを切り替える" })).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "collapse sidebar" }))
    expect(within(mainHeader).getByRole("button", { name: "サイドバーを切り替える" })).toBeTruthy()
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
