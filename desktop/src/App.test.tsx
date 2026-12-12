// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import App from "./App"
import { applyLanguage } from "@/lib/i18n"
import { useProjects, type ProjectsContextType } from "@/hooks/useProjects"

const build = vi.hoisted(() => ({ development: false }))
vi.mock("@/lib/build-channel", () => ({ get isDevelopmentBuild() { return build.development }, isFatBuild: false }))

const nativeWindow = vi.hoisted(() => ({
  minimize: vi.fn(async () => {}),
  toggleMaximize: vi.fn(async () => {}),
  close: vi.fn(async () => {}),
  isMaximized: vi.fn(async () => false),
  resized: undefined as undefined | (() => void),
  stop: vi.fn(),
  onResized: vi.fn(async (handler: () => void) => {
    nativeWindow.resized = handler
    return nativeWindow.stop
  }),
}))
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => nativeWindow }))

const backendSync = vi.hoisted(() => ({
  appLog: vi.fn(),
  handler: undefined as undefined | (() => void),
  invalidate: vi.fn(),
  listen: vi.fn(async (_event: string, handler: () => void) => {
    backendSync.handler = handler
    return backendSync.stop
  }),
  stop: vi.fn(),
}))

vi.mock("@tauri-apps/api/event", () => ({ listen: backendSync.listen }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: backendSync.appLog }))
vi.mock("@/lib/models", () => ({ invalidateModels: backendSync.invalidate }))
// plugin の入れ替えの合図（#74）は lib/plugins が自分で listen する。ここでは LLM の接続先の listener だけを数える。
vi.mock("@/lib/plugins", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/plugins")>()),
  onPluginsChanged: vi.fn(async () => () => {}),
}))

vi.mock("@/hooks/useProjects", () => ({
  useProjects: vi.fn(),
}))

const themeMount = vi.hoisted(() => vi.fn())
vi.mock("@/hooks/useTheme", () => ({ useTheme: themeMount }))

const projectProviderProps = vi.hoisted(() => ({
  current: undefined as undefined | { syncRole?: string; onPendingChange?: (pending: boolean) => void },
}))
vi.mock("@/hooks/projects-provider", () => ({
  ProjectsProvider: ({
    children,
    syncRole,
    onPendingChange,
  }: {
    children: ReactNode
    syncRole?: string
    onPendingChange?: (pending: boolean) => void
  }) => {
    projectProviderProps.current = { syncRole, onPendingChange }
    return <>{children}</>
  },
}))

vi.mock("@/hooks/setup-provider", () => ({
  SetupProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
}))

vi.mock("@/hooks/secrets-provider", () => ({
  SecretsProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
}))

vi.mock("@/components/layout", () => ({
  Layout: ({ children, title }: { children: ReactNode; title?: string }) => <div data-testid="app-shell" data-title={title}>{children}</div>,
}))

// 実行中ターンを抱えた中央 AI ペインの代役（#1967）。unmount で失われるもの——ローカル
// state（走っている会話と「考え中」）と Agent 一覧への publish——を両方持たせ、
// マウント通番を DOM へ出す。AppShell が作り直されれば通番が変わるので、「unmount されて
// いない」ことを再マウントと区別して確かめられる。
const panelMounts = vi.hoisted(() => ({ count: 0 }))

vi.mock("@/components/ai-agent-panel", async () => {
  const { useState } = await import("react")
  const { useAgentRuns, useRegisterAgentRuns } = await import("@/hooks/useAgentRuns")

  return {
    AiAgentPanel: () => {
      const [mountId] = useState(() => ++panelMounts.count)
      const [chat] = useState(() => ({ id: "s1", thinking: true }))
      useRegisterAgentRuns(
        chat.thinking
          ? [
              {
                id: `${RUNNING_PROJECT.path}::work::${chat.id}`,
                projectPath: RUNNING_PROJECT.path,
                agent: "work" as const,
                detail: "考え中",
                startedAt: 1,
              },
            ]
          : []
      )
      const { runs } = useAgentRuns()
      return (
        <div data-testid="ai-panel" data-mount-id={mountId}>
          {chat.thinking && <span>考え中</span>}
          <span data-testid="live-runs">
            {runs
              .filter((run) => run.status === "running")
              .map((run) => run.id)
              .join(",")}
          </span>
        </div>
      )
    },
  }
})

vi.mock("@/pages/WelcomePage", () => ({
  default: () => <div>Welcome page</div>,
}))

vi.mock("@/pages/SettingsPage", () => ({
  default: () => <div>Settings page</div>,
}))

vi.mock("@/components/setup-consent-dialog", () => ({
  SetupConsentDialog: () => null,
}))

vi.mock("@/components/setup-progress-indicator", () => ({
  SetupProgressIndicator: () => null,
}))

const RUNNING_PROJECT = { name: "client", path: "/reg/client" }

const baseProjectsContext: ProjectsContextType = {
  projects: [],
  isLoading: false,
  error: null,
  initialLoaded: true,
  refresh: vi.fn(),
  importProject: vi.fn(),
  planRestructure: vi.fn(),
  applyRestructure: vi.fn(),
  createProject: vi.fn(),
  removeProject: vi.fn(),
  setFavorite: vi.fn(),
  relinkProject: vi.fn(),
}

function setProjectsContext(overrides: Partial<ProjectsContextType>) {
  vi.mocked(useProjects).mockReturnValue({ ...baseProjectsContext, ...overrides })
}

function renderRoutes() {
  return render(<App />)
}

describe("AI provider の window 間同期", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    backendSync.handler = undefined
    backendSync.appLog.mockResolvedValue(undefined)
    window.history.replaceState({}, "", "/projects")
    setProjectsContext({ projects: [RUNNING_PROJECT] })
  })

  afterEach(cleanup)

  it("main が listener を一つだけ持ち、変更通知で model cache を無効化する", async () => {
    renderRoutes()
    await waitFor(() => expect(backendSync.listen).toHaveBeenCalledExactlyOnceWith("llm-backend-changed", expect.any(Function)))
    backendSync.handler?.()
    expect(backendSync.invalidate).toHaveBeenCalledTimes(1)
  })

  it("遅れて登録された listener も unmount 済みなら直ちに解除する", async () => {
    let settle!: (stop: typeof backendSync.stop) => void
    backendSync.listen.mockReturnValueOnce(new Promise((resolve) => { settle = resolve }))
    const view = renderRoutes()
    view.unmount()
    settle(backendSync.stop)
    await waitFor(() => expect(backendSync.stop).toHaveBeenCalledTimes(1))
  })
})

describe("platform別titlebar領域（#1126 / #1995）", () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllEnvs()
    build.development = false
  })

  beforeEach(() => {
    vi.clearAllMocks()
    window.history.replaceState({}, "", "/projects")
    setProjectsContext({ projects: [RUNNING_PROJECT] })
  })

  it.each(["darwin", "windows", "linux"])("%s development identity survives startup states", (platform) => {
    vi.stubEnv("TAURI_ENV_PLATFORM", platform)
    build.development = true
    for (const context of [
      { projects: [], initialLoaded: false },
      { projects: [], initialLoaded: true },
      { projects: [RUNNING_PROJECT], initialLoaded: true },
    ]) {
      setProjectsContext(context)
      const view = renderRoutes()
      expect(screen.getByTestId("development-badge").textContent).toBe("開発版")
      expect(screen.getByTestId("app-frame").style.getPropertyValue("--titlebar-height")).toBe(platform === "darwin" ? "28px" : platform === "windows" ? "32px" : "24px")
      expect(document.querySelectorAll(".app-titlebar")).toHaveLength(1)
      expect(screen.queryByRole("button", { name: "最小化" }) !== null).toBe(platform === "windows")
      expect(document.querySelector("[data-tauri-drag-region]") !== null).toBe(platform !== "linux")
      view.unmount()
    }
  })

  it("darwinでは28pxのdrag-regionとoffsetを維持する", () => {
    vi.stubEnv("TAURI_ENV_PLATFORM", "darwin")

    renderRoutes()

    expect(document.querySelector("[data-tauri-drag-region]")).not.toBeNull()
    expect(screen.getByTestId("app-frame").style.getPropertyValue("--titlebar-height")).toBe("28px")
  })

  it("Linux stableではdrag-regionを描画せずoffsetを0にする", () => {
    vi.stubEnv("TAURI_ENV_PLATFORM", "linux")

    renderRoutes()

    expect(document.querySelector("[data-tauri-drag-region]")).toBeNull()
    expect(screen.getByTestId("app-frame").style.getPropertyValue("--titlebar-height")).toBe("0px")
    expect(screen.queryByRole("button", { name: "最小化" })).toBeNull()
  })

  it("Windows stableにも濃紺のタイトルバーと操作を表示し開発版バッジを表示しない", () => {
    vi.stubEnv("TAURI_ENV_PLATFORM", "windows")
    renderRoutes()
    expect(screen.getByTestId("app-frame").style.getPropertyValue("--titlebar-height")).toBe("32px")
    expect(document.querySelector(".windows-titlebar[data-tauri-drag-region]")).not.toBeNull()
    expect(document.querySelector(".windows-titlebar")?.className).toContain("bg-[#0E2A3A]")
    expect(document.querySelector(".windows-stable-titlebar .windows-titlebar-icon")).not.toBeNull()
    expect(screen.getByText("doggies")).not.toBeNull()
    expect(screen.queryByTestId("development-badge")).toBeNull()
    expect(document.querySelector(".development-chrome")).toBeNull()
    expect(screen.getByRole("button", { name: "最小化" })).not.toBeNull()
  })

  it("Windowsの窓ボタンはnative操作へ渡し、閉じる要求はdestroyせずcloseを使う", async () => {
    vi.stubEnv("TAURI_ENV_PLATFORM", "windows")
    build.development = true
    const view = renderRoutes()
    await waitFor(() => expect(nativeWindow.onResized).toHaveBeenCalled())
    fireEvent.click(screen.getByRole("button", { name: "最小化" }))
    fireEvent.click(screen.getByRole("button", { name: "最大化" }))
    fireEvent.click(screen.getByRole("button", { name: "閉じる" }))
    expect(nativeWindow.minimize).toHaveBeenCalledTimes(1)
    expect(nativeWindow.toggleMaximize).toHaveBeenCalledTimes(1)
    expect(nativeWindow.close).toHaveBeenCalledTimes(1)
    nativeWindow.isMaximized.mockResolvedValueOnce(true)
    await act(async () => nativeWindow.resized?.())
    expect(screen.getByRole("button", { name: "元に戻す" })).not.toBeNull()
    view.unmount()
    expect(nativeWindow.stop).toHaveBeenCalledTimes(1)
  })

  it("Windowsの窓操作が失敗したら操作名と理由を既存applogへ残す", async () => {
    vi.stubEnv("TAURI_ENV_PLATFORM", "windows")
    build.development = true
    nativeWindow.minimize.mockRejectedValueOnce(new Error("permission denied"))
    renderRoutes()
    fireEvent.click(screen.getByRole("button", { name: "最小化" }))
    await waitFor(() => expect(backendSync.appLog).toHaveBeenCalledWith(expect.stringContaining("minimize: permission denied")))
  })
})

// #1865 の起動ゲート。**初回 load（initialLoaded === false）の文脈でだけ**効く（#1967）。
describe("AppRoutes project startup states (#1865)", () => {
  afterEach(cleanup)

  beforeEach(() => {
    vi.clearAllMocks()
    projectProviderProps.current = undefined
    panelMounts.count = 0
    window.history.replaceState({}, "", "/projects")
  })

  it("初回load中はloadingをerror・empty・projectsより優先する", () => {
    setProjectsContext({
      projects: [RUNNING_PROJECT],
      initialLoaded: false,
      isLoading: true,
      error: "読み込み失敗",
    })

    renderRoutes()

    expect(screen.getByRole("status").textContent).toContain("プロジェクトを読み込んでいます")
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByText("Welcome page")).toBeNull()
    expect(screen.queryByTestId("app-shell")).toBeNull()
  })

  it("初回loadの失敗をemptyより優先し、再試行でrefreshする", () => {
    const refresh = vi.fn().mockResolvedValue(undefined)
    setProjectsContext({ projects: [], initialLoaded: false, error: "一覧を取得できません", refresh })

    renderRoutes()

    expect(screen.getByRole("alert").textContent).toContain("一覧を取得できません")
    expect(screen.queryByText("Welcome page")).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "再試行" }))
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it("正常なemptyだけをWelcomePageへ送る", () => {
    setProjectsContext({ projects: [] })

    renderRoutes()

    expect(screen.getByText("Welcome page")).not.toBeNull()
    expect(screen.queryByTestId("app-shell")).toBeNull()
  })

  it("loaded-projectsはAppShellを表示する", () => {
    setProjectsContext({ projects: [RUNNING_PROJECT] })

    renderRoutes()

    expect(screen.getByTestId("app-shell")).not.toBeNull()
    expect(screen.queryByText("Welcome page")).toBeNull()
    expect(projectProviderProps.current).toEqual({ syncRole: "main", onPendingChange: undefined })
  })

  it("missing projectもloaded-projectsとして既存復旧経路へ渡す", () => {
    setProjectsContext({ projects: [{ name: "gone", path: "/reg/gone", missing: true }] })

    renderRoutes()

    expect(screen.getByTestId("app-shell")).not.toBeNull()
    expect(screen.queryByText("Welcome page")).toBeNull()
  })
})

// AiAgentPanel を含むサブツリーの寿命に関する契約（#1395 が App.tsx のコメントで約束し、
// #1892（#1865）が破り、#1967 で戻したもの）。ここが落ちたら「レジストリの状態で
// AppShell を差し替える分岐」が再び入ったということ——実行中のハスキーのターン・停止
// ハンドル・Agent 一覧への publish が全部消える。文言ではなく**同一インスタンスのまま**か
// （マウント通番）で判定する。
describe("AppShell の寿命はレジストリ操作から独立（契約 / #1395 / #1967）", () => {
  afterEach(cleanup)

  beforeEach(() => {
    vi.clearAllMocks()
    projectProviderProps.current = undefined
    panelMounts.count = 0
    window.history.replaceState({}, "", "/projects")
  })

  /** 実行中ターンを抱えた中央 AI ペインが「同じインスタンスのまま生きている」ことを確かめる。 */
  function expectPanelAlive(mountId: string | undefined) {
    expect(screen.getByTestId("app-shell")).not.toBeNull()
    expect(screen.getByTestId("ai-panel").dataset.mountId).toBe(mountId)
    expect(screen.getByText("考え中")).not.toBeNull()
    expect(screen.getByTestId("live-runs").textContent).toContain(`${RUNNING_PROJECT.path}::work::s1`)
  }

  it("表示言語を往復しても実行中ターンと稼働登録は同じインスタンスに残る", () => {
    setProjectsContext({ projects: [RUNNING_PROJECT] })
    renderRoutes()
    const mountId = screen.getByTestId("ai-panel").dataset.mountId
    try {
      act(() => applyLanguage("en"))
      expect(screen.getByTestId("app-shell").dataset.title).toBe("Project")
      expectPanelAlive(mountId)
      act(() => applyLanguage("ja"))
      expect(screen.getByTestId("app-shell").dataset.title).toBe("プロジェクト")
      expectPanelAlive(mountId)
      expect(panelMounts.count).toBe(1)
    } finally { act(() => applyLanguage("ja")) }
  })

  it("レジストリ操作中（isLoading が再び true）でも AppShell は unmount されない", () => {
    setProjectsContext({ projects: [RUNNING_PROJECT] })
    const { rerender } = renderRoutes()
    const mountId = screen.getByTestId("ai-panel").dataset.mountId
    expectPanelAlive(mountId)

    // 新規作成 / インポート / 削除 / ★トグル / relink の実行中に相当する状態。
    setProjectsContext({ projects: [RUNNING_PROJECT], isLoading: true })
    rerender(<App />)
    expectPanelAlive(mountId)

    // 完了してレジストリが差し替わっても同じ。
    setProjectsContext({ projects: [RUNNING_PROJECT, { name: "added", path: "/reg/added" }] })
    rerender(<App />)
    expectPanelAlive(mountId)
    expect(panelMounts.count).toBe(1)
  })

  it("レジストリの読み直しが失敗（error）しても AppShell は unmount されない", () => {
    setProjectsContext({ projects: [RUNNING_PROJECT] })
    const { rerender } = renderRoutes()
    const mountId = screen.getByTestId("ai-panel").dataset.mountId

    setProjectsContext({ projects: [RUNNING_PROJECT], error: "レジストリを読み直せません" })
    rerender(<App />)

    expectPanelAlive(mountId)
    expect(screen.queryByRole("alert")).toBeNull()
    expect(panelMounts.count).toBe(1)
  })

  it("mainがtheme lifecycleを所有し、/settingsはproject shellへ戻す", async () => {
    window.history.replaceState({}, "", "/settings")
    setProjectsContext({ projects: [RUNNING_PROJECT] })

    renderRoutes()

    await waitFor(() => expect(window.location.pathname).toBe("/projects"))
    expect(themeMount).toHaveBeenCalled()
    expect(screen.queryByText("Settings page")).toBeNull()
    expectPanelAlive(screen.getByTestId("ai-panel").dataset.mountId)
    expect(panelMounts.count).toBe(1)
  })
})
