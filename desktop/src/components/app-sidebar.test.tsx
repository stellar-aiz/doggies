import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// 左ペインのプロジェクト行から登録を解除する導線（#1446）と、初期選択がユーザーの選択を
// 上書きしないこと（#1398）。
// - AC-1/AC-2: 行に「…」メニューがあり、開くと「削除」項目が出る
// - AC-3: 「削除」→ 確認ダイアログ → 確定で removeProject(path) が 1 回だけ呼ばれる
// - AC-4: 確認ダイアログのキャンセルでは removeProject を呼ばない
// 実機（Tauri）では画面自動操作が使えないため、メニュー → 確認 → 呼び出しの配線は
// このテストが検証の正典（docs/history/20260729_desktop-ui-uat-evidence.md）。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter, useLocation } from "react-router-dom"
import type { ReactNode } from "react"
import type { ProjectEntry } from "@/lib/projects"

const { appLogMock, openSettingsWindowMock, removeProjectMock, setFavoriteMock, projectsMock, runsMock, DEFAULT_PROJECTS } = vi.hoisted(() => {
  const DEFAULT_PROJECTS: { name: string; path: string; missing?: boolean; favorite?: boolean }[] = [
    { name: "client_a", path: "/reg/client_a" },
    { name: "client_b", path: "/reg/client_b", missing: true },
  ]
  return {
    appLogMock: vi.fn(),
    openSettingsWindowMock: vi.fn(),
    removeProjectMock: vi.fn(),
    setFavoriteMock: vi.fn(),
    projectsMock: { current: DEFAULT_PROJECTS },
    runsMock: { current: [] as import("@/hooks/useAgentRuns").AgentRun[] },
    DEFAULT_PROJECTS,
  }
})

vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({
    projects: projectsMock.current,
    isLoading: false,
    error: null,
    initialLoaded: true,
    refresh: vi.fn(),
    importProject: vi.fn(),
    createProject: vi.fn(),
    removeProject: removeProjectMock,
    setFavorite: setFavoriteMock,
    relinkProject: vi.fn(),
  }),
}))

vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({ liveSession: null, generatingSessions: [] }),
}))

vi.mock("@/hooks/useAgentRuns", () => ({
  useAgentRuns: () => ({ runs: runsMock.current, publish: vi.fn(), retract: vi.fn(), dismiss: vi.fn() }),
}))

// 登録ダイアログはネイティブのフォルダ選択ダイアログを叩くだけなので、この画面では起動しない。
vi.mock("@/lib/dialog", () => ({ chooseDirectory: vi.fn() }))
vi.mock("@/lib/path", () => ({ joinPath: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: appLogMock }))
vi.mock("@/lib/settings-window", () => ({ openSettingsWindow: openSettingsWindowMock }))
// ダイアログの中身は project-settings-dialog.test.tsx が見る。ここは「どの案件を対象に開いたか」だけ。
vi.mock("@/components/project-settings-dialog", () => ({
  ProjectSettingsDialog: ({ open, projectDir }: { open: boolean; projectDir?: string }) =>
    open ? <div role="dialog" aria-label="プロジェクト設定">{projectDir}</div> : null,
}))

const providerState = vi.hoisted(() => ({ resolve: vi.fn(), listener: undefined as undefined | (() => void) }))
vi.mock("@/lib/llm-backend", () => ({ resolveLlmBackend: providerState.resolve }))
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async (_event: string, callback: () => void) => {
    providerState.listener = callback
    return () => { providerState.listener = undefined }
  }),
}))

import { AppSidebar } from "./app-sidebar"
import { SidebarProvider as PaneTestSidebarProvider } from "@/components/ui/sidebar"

// jsdom に無い API を Radix（Sidebar / DropdownMenu）が直に触るため補う。
beforeAll(() => {
  window.matchMedia = vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })
})

beforeEach(() => {
  appLogMock.mockResolvedValue(undefined)
  openSettingsWindowMock.mockResolvedValue(undefined)
  providerState.resolve.mockResolvedValue("claude")
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  projectsMock.current = DEFAULT_PROJECTS
  runsMock.current = []
})

const wrap = (node: ReactNode) =>
  render(
    <MemoryRouter initialEntries={["/projects"]}>
      <SidebarProvider>
        {node}
        <LocationProbe />
      </SidebarProvider>
    </MemoryRouter>
  )

function LocationProbe() {
  return <span data-testid="location">{useLocation().pathname}</span>
}

// Radix は開いている間 body に pointer-events:none を敷くため、userEvent の既定チェックを外す。
const user = () => userEvent.setup({ pointerEventsCheck: 0 })

const renderSidebar = () => wrap(<AppSidebar activeProject={null} onSelectProject={vi.fn()} />)

describe("選択中プロジェクトの Provider（#3073）", () => {
  it("実効値を表示し、設定変更とプロジェクト切替に追随する", async () => {
    const a = { name: "a", path: "/reg/a" }
    const b = { name: "b", path: "/reg/b" }
    providerState.resolve.mockImplementation(async (_root: string, path: string) => path === a.path ? "claude" : "codex")
    const { rerender } = wrap(<AppSidebar activeProject={a} onSelectProject={vi.fn()} />)
    expect(await screen.findByText("Claude")).toBeTruthy()
    providerState.resolve.mockResolvedValue("codex")
    act(() => providerState.listener?.())
    expect(await screen.findByText("Codex")).toBeTruthy()
    providerState.resolve.mockResolvedValue("claude")
    rerender(<MemoryRouter><SidebarProvider><AppSidebar activeProject={b} onSelectProject={vi.fn()} /></SidebarProvider></MemoryRouter>)
    expect(await screen.findByText("Claude")).toBeTruthy()
    expect(providerState.resolve).toHaveBeenCalledWith(expect.any(String), b.path)
    await user().click(screen.getByRole("button", { name: "設定" }))
    expect(openSettingsWindowMock).toHaveBeenCalledTimes(1)
  })
})

/** 対象プロジェクト行の「…」を開き、「削除」を選ぶ。 */
async function openRemoveConfirm(projectName: string) {
  const u = user()
  await u.click(screen.getByRole("button", { name: `${projectName} の操作` }))
  await u.click(await screen.findByRole("menuitem", { name: "削除" }))
  return u
}

// 実機（Tauri）では画面自動操作が使えないため、左ペインの登録導線が「作成とインポートの
// 両方を同じ場所に持つ」ことはここが検証の正典（docs/history/20260729_desktop-ui-uat-evidence.md）。
describe("AppSidebar の登録導線（#1740）", () => {
  it("上部メニューに「新規作成」と「インポート」が並ぶ", () => {
    renderSidebar()

    const create = screen.getByRole("button", { name: "新規作成" })
    const importBtn = screen.getByRole("button", { name: "インポート" })
    // 同一の SidebarMenu（1 行）に並んでいる = 親 <ul> が同じ
    expect(create.closest("ul")).toBe(importBtn.closest("ul"))
  })

  it("「インポート」から設定画面を経ずにインポートダイアログを開ける", async () => {
    renderSidebar()

    await user().click(screen.getByRole("button", { name: "インポート" }))

    expect(await screen.findByRole("dialog", { name: "既存プロジェクトをインポート" })).toBeTruthy()
  })

  it("「新規作成」のダイアログには登録名の入力欄が無い", async () => {
    renderSidebar()

    await user().click(screen.getByRole("button", { name: "新規作成" }))

    const dialog = await screen.findByRole("dialog", { name: "新しいプロジェクトを作成" })
    expect(screen.getByRole("button", { name: "作成先の親フォルダを選択" })).toBeTruthy()
    expect(screen.queryByLabelText(/登録名/)).toBeNull()
    // 残るテキスト入力は新規フォルダ名（= 登録名。#1863 で復活）と org（任意）だけ
    // （親フォルダはボタン、種別は select）。
    expect([...dialog.querySelectorAll("input")].map((el) => el.id)).toEqual([
      "new-project-folder-name",
      "new-project-org-id",
    ])
  })
})

describe("AppSidebar の設定ウィンドウ導線（#1920）", () => {
  it("headerをmainと同じ高さに揃え、subtitleを出さず、展開中だけtoggleを置く", async () => {
    const view = renderSidebar()
    const header = view.container.querySelector('[data-sidebar="header"]')

    expect(header).not.toBeNull()
    expect(header?.classList.contains("h-14")).toBe(true)
    expect(screen.queryByText("Multi-Agent Console")).toBeNull()

    const trigger = within(header as HTMLElement).getByRole("button", { name: "サイドバーを切り替える" })
    // #1994: 展開中は「閉じる」操作なのでキャレット付き。lucide-react はアイコンごとに
    // `lucide-<kebab-name>` class を付けるので、classList のトークン一致で種別を判定できる。
    expect(trigger.querySelector("svg")?.classList.contains("lucide-panel-left-close")).toBe(true)
    await user().click(trigger)
    expect(within(header as HTMLElement).queryByRole("button", { name: "サイドバーを切り替える" })).toBeNull()
  })

  it("左下には「設定」だけがあり、所属の名簿の入口は無い（#3621）", () => {
    renderSidebar()

    const settings = screen.getByRole("button", { name: "設定" })
    expect(Array.from(settings.closest("li")!.querySelectorAll("button"))).toEqual([settings])
    expect(screen.queryByRole("button", { name: "所属の名簿" })).toBeNull()
  })

  it("設定ボタンは専用ウィンドウを開き、mainのrouteを変更しない", async () => {
    renderSidebar()

    await user().click(screen.getByRole("button", { name: "設定" }))

    expect(openSettingsWindowMock).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId("location").textContent).toBe("/projects")
  })

  it("open失敗を利用者へ表示し、app logへ記録する", async () => {
    openSettingsWindowMock.mockRejectedValueOnce(new Error("open failed"))
    renderSidebar()

    await user().click(screen.getByRole("button", { name: "設定" }))

    expect((await screen.findByRole("alert")).textContent).toContain("設定ウィンドウを開けませんでした")
    expect(appLogMock).toHaveBeenCalledWith(expect.stringContaining("open failed"))
    expect(screen.getByTestId("location").textContent).toBe("/projects")
  })
})

describe("AppSidebar のプロジェクト行メニュー（#1446）", () => {
  it("行ごとに「…」メニューがあり、開くと「削除」が出る", async () => {
    renderSidebar()

    expect(screen.getByRole("button", { name: "client_a の操作" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "client_b の操作" })).toBeTruthy()

    await user().click(screen.getByRole("button", { name: "client_a の操作" }))

    expect(await screen.findByRole("menuitem", { name: "削除" })).toBeTruthy()
  })

  it("「削除」→ 確認ダイアログ確定で removeProject(path) を 1 回だけ呼ぶ", async () => {
    renderSidebar()

    const u = await openRemoveConfirm("client_a")

    // フォルダ自体は消えないことがダイアログに明示されている
    expect(await screen.findByText(/フォルダやファイル自体は削除しません/)).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "削除" }))

    expect(removeProjectMock).toHaveBeenCalledTimes(1)
    expect(removeProjectMock).toHaveBeenCalledWith("/reg/client_a")
  })

  it("確認ダイアログをキャンセルすると removeProject を呼ばない", async () => {
    renderSidebar()

    const u = await openRemoveConfirm("client_a")
    await u.click(await screen.findByRole("button", { name: "キャンセル" }))

    expect(removeProjectMock).not.toHaveBeenCalled()
  })

  it("missing（失効）の行からも同じ導線で削除できる", async () => {
    renderSidebar()

    const u = await openRemoveConfirm("client_b")
    await u.click(await screen.findByRole("button", { name: "削除" }))

    expect(removeProjectMock).toHaveBeenCalledWith("/reg/client_b")
  })

  it("選択中と別の行から、その行の案件を対象にプロジェクト設定を開き、選択は動かさない（#3392）", async () => {
    const onSelectProject = vi.fn()
    wrap(<AppSidebar activeProject={DEFAULT_PROJECTS[0]} onSelectProject={onSelectProject} />)
    const u = user()

    await u.click(screen.getByRole("button", { name: "client_b の操作" }))
    await u.click(await screen.findByRole("menuitem", { name: "プロジェクト設定" }))
    // メニューが閉じた後も、ダイアログは行の案件を対象に開いたまま。
    expect(screen.queryByRole("menu")).toBeNull()
    expect((await screen.findByRole("dialog", { name: "プロジェクト設定" })).textContent).toBe("/reg/client_b")
    expect(onSelectProject).not.toHaveBeenCalled()
  })
})

// レジストリの更新（★トグル・インポート・削除・relink・再読込）は projects を新しい配列に
// 差し替え、さらに isLoading 経由で AppShell ごと unmount → 再 mount させる（App.tsx）。
// どちらの経路でも初期選択 effect が走るため、条件を「未選択のときだけ」に狭めた（#1398）。
// 実機では画面自動操作が使えないので、この配線はここが検証の正典。
describe("初期選択がユーザーの選択を上書きしない（#1398）", () => {
  const ALPHA: ProjectEntry = { name: "alpha", path: "/reg/alpha" }
  const CLIENT_C: ProjectEntry = { name: "client_c", path: "/reg/client_c" }
  const ZETA_FAV: ProjectEntry = { name: "zeta", path: "/reg/zeta", favorite: true }

  const renderWith = (projects: ProjectEntry[], activeProject: ProjectEntry | null) => {
    projectsMock.current = projects
    const onSelectProject = vi.fn()
    const { rerender } = wrap(<AppSidebar activeProject={activeProject} onSelectProject={onSelectProject} />)
    const update = (nextProjects: ProjectEntry[], nextActive: ProjectEntry | null) => {
      projectsMock.current = nextProjects
      rerender(
        <MemoryRouter>
          <SidebarProvider>
            <AppSidebar activeProject={nextActive} onSelectProject={onSelectProject} />
          </SidebarProvider>
        </MemoryRouter>
      )
    }
    return { onSelectProject, update }
  }

  it("未選択なら一覧最上部（お気に入り先頭）を選ぶ（AC-4）", () => {
    const { onSelectProject } = renderWith([ALPHA, CLIENT_C, ZETA_FAV], null)

    expect(onSelectProject).toHaveBeenCalledWith(ZETA_FAV.path)
  })

  it("お気に入りが無ければ、レジストリ登録順ではなく表示順の先頭を選ぶ", () => {
    // 登録順の先頭（= 最初に登録したプロジェクト）へ飛んでいたのが今回の報告の症状。
    const { onSelectProject } = renderWith([{ name: "confidential_terraform", path: "/reg/ct" }, ALPHA], null)

    expect(onSelectProject).toHaveBeenCalledWith(ALPHA.path)
  })

  it("選択中はレジストリが更新されても選択を動かさない（AC-1 / AC-3'）", () => {
    const { onSelectProject, update } = renderWith([ALPHA, CLIENT_C], CLIENT_C)
    expect(onSelectProject).not.toHaveBeenCalled()

    // ★トグル / インポート / 削除はいずれも projects を新しい配列に差し替える
    update([{ ...ALPHA, favorite: true }, CLIENT_C], CLIENT_C)

    expect(onSelectProject).not.toHaveBeenCalled()
  })

  it("選択中プロジェクトが一覧から消えたら選び直す（AC-5）", () => {
    const { onSelectProject, update } = renderWith([ALPHA, CLIENT_C], CLIENT_C)

    // 削除されると Layout の純粋導出（projects.find）が null に落ちる
    update([ALPHA], null)

    expect(onSelectProject).toHaveBeenCalledWith(ALPHA.path)
  })
})

// 作業行から会話へ戻る遷移（#3126）。Rust は受け取った登録パスを projectDir として返すので、
// 作業行のパスは登録一覧と一致する。一致しなければ遷移せず、見送ったことを applog に残す。
describe("AppSidebar — 作業行からの遷移（#3126）", () => {
  const PROJECT = { name: "client_a", path: String.raw`C:\reg\client_a` }
  const run = (projectPath: string): import("@/hooks/useAgentRuns").AgentRun => ({
    id: `${projectPath}::sk1-a`, projectPath, projectName: "client_a", agent: "plan",
    target: { kind: "thread", chatId: "sk1-a" }, activity: "maintaining-context", startedAt: 1, status: "running",
  })

  const clickRun = () => user().click(screen.getByLabelText(/稼働中/).closest("button")!)

  it("登録パスの作業行は、その project・Doberman・会話を遷移先に渡す（AC-4 / AC-5）", async () => {
    projectsMock.current = [PROJECT]
    runsMock.current = [run(PROJECT.path)]
    const onSelectProject = vi.fn().mockResolvedValue(true)
    wrap(<AppSidebar activeProject={PROJECT} onSelectProject={onSelectProject} />)

    await clickRun()

    expect(onSelectProject).toHaveBeenCalledWith(PROJECT.path, "plan", { kind: "thread", chatId: "sk1-a" })
    expect(appLogMock).not.toHaveBeenCalledWith(expect.stringContaining("[agent-rail]"))
  })

  it("#3435: 整備の作業行は、その project の Doberman のホームを遷移先に渡す", async () => {
    projectsMock.current = [PROJECT]
    runsMock.current = [{ ...run(PROJECT.path), id: `${PROJECT.path}::plan::patrol-minutes`, target: { kind: "home" }, activity: "tidying-minutes" }]
    const onSelectProject = vi.fn().mockResolvedValue(true)
    wrap(<AppSidebar activeProject={PROJECT} onSelectProject={onSelectProject} />)

    await clickRun()

    expect(onSelectProject).toHaveBeenCalledWith(PROJECT.path, "plan", { kind: "home" })
  })

  it("登録に無いパスの作業行は遷移せず、見送ったことを applog に残す（AC-7）", async () => {
    projectsMock.current = [PROJECT]
    runsMock.current = [run(String.raw`\\?\C:\reg\client_a`)]
    const onSelectProject = vi.fn().mockResolvedValue(true)
    wrap(<AppSidebar activeProject={PROJECT} onSelectProject={onSelectProject} />)

    await clickRun()

    expect(onSelectProject).not.toHaveBeenCalled()
    expect(appLogMock).toHaveBeenCalledTimes(1)
    expect(appLogMock).toHaveBeenCalledWith(String.raw`[agent-rail] run project not registered agent=plan project=\\?\C:\reg\client_a`)
  })
})

const SidebarProvider = (props: import("react").ComponentProps<typeof PaneTestSidebarProvider>) => <PaneLayoutProvider><PaneTestSidebarProvider {...props} /></PaneLayoutProvider>
