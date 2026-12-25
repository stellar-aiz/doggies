import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #1728: 停止から時間経過で自動 kill する経路を全廃したため、畳めないまま止まった会議の
// 唯一の出口は「ユーザーが強制終了を押す」になった。押せる場所が live ビューにしか無いと
// 議事録生成中（post）にハングした会議を畳めなくなるので、post ビューの強制終了導線を固定する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"
import type { ListenSession } from "@/hooks/useListenSession"
import { readProjectFile } from "@/lib/project-files"

const PROJECT = "/proj/a"

const { sessionMock, killMock, stopMock, startMock } = vi.hoisted(() => ({
  sessionMock: { current: null as ListenSession | null },
  killMock: vi.fn(),
  stopMock: vi.fn(),
  startMock: vi.fn(),
}))

vi.mock('@/lib/user-settings', () => ({
  // モデルの選択（#2993）はこの画面の検査の外。whisper を使わない PC として出さない。
  getTranscriptionInUse: vi.fn(async () => []),
}))

vi.mock("@/components/layout", () => ({
  // 会議はそのプロジェクトで開始したもの（#3474 以降、画面はプロジェクトのパスで会議を引く）。
  useActiveProject: () => ({ name: "ProjA", path: sessionMock.current?.projectDir ?? PROJECT }),
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))

vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({
    states: { shepherd: { phase: "completed", assets: {} }, husky: { phase: "completed", assets: {} } },
    consentGiven: true,
    giveConsent: vi.fn(),
  }),
}))

vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({
    sessions: sessionMock.current ? { [PROJECT]: sessionMock.current } : {},
    liveSession: null,
    generatingSessions: [],
    start: startMock,
    stop: stopMock,
    kill: killMock,
    clear: vi.fn(),
  }),
}))
// 文脈のメンテ（#1872）も AgentRunsProvider の導出元。ここでは走っていない状態で固定する。
vi.mock("@/hooks/useDobermanChat", () => ({
  useDobermanChat: () => ({ jobs: {} }),
}))
vi.mock("@/hooks/useProjects", () => ({ useProjects: () => ({ projects: [{ name: "ProjA", path: PROJECT }] }) }))
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
vi.mock("@/lib/shepherd", () => ({
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
  // 開始前カードの言語トグルの既定（#1732）。lib の実定数と同値。
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    listMinutes: vi.fn(async () => []),
    readProjectFile: vi.fn(async () => ""),
    writeProjectFile: vi.fn(async () => {}),
  })
})

/** 議事録生成中（post かつ議事録・エラー未着）のセッション。 */
const generatingSession = (overrides: Partial<ListenSession> = {}): ListenSession => ({
  id: "listen-1",
  projectDir: PROJECT,
  projectName: "ProjA",
  phase: "post",
  liveStatus: "listening",
  statusLine: null,
  errorMsg: null,
  transcript: [],
  rootQuestion: null,
  startedAt: 0,
  stopRequested: true,
  minutes: null,
  processExited: false,
  warnings: [],
  ...overrides,
})

const paneTree = () => (
    <MinutesJobProvider><PostMeetingExtrasProvider>
    <MinutesCorrectChatProvider>
      <AgentRunsProvider>
        <ShepherdPane />
      </AgentRunsProvider>
    </MinutesCorrectChatProvider>
    </PostMeetingExtrasProvider></MinutesJobProvider>
)

const renderPane = () => render(paneTree())

afterEach(() => {
  cleanup()
  sessionMock.current = null
  vi.clearAllMocks()
})

describe("ShepherdPane の議事録生成中の強制終了導線（#1728）", () => {
  it("生成中は強制終了を押せて、確認したらプロセスツリーを落とす", async () => {
    const user = userEvent.setup()
    sessionMock.current = generatingSession()
    renderPane()

    expect(screen.getByText('会議後の処理')).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "強制終了" }))

    // 議事録を失う操作なので確認を挟む。キャンセルの間は kill しない。
    expect(killMock).not.toHaveBeenCalled()
    await user.click(screen.getByRole("button", { name: "強制終了する" }))
    expect(killMock).toHaveBeenCalledWith("listen-1", "force_button")
  })

  it("プロセスが終了済みなら強制終了は出さず「スタンバイに戻る」だけにする", () => {
    sessionMock.current = generatingSession({
      processExited: true,
      minutes: { path: "1_Communication/Minutes/m.md", text: "# 議事録" },
    })
    renderPane()

    expect(screen.queryByRole("button", { name: "強制終了" })).toBeNull()
    expect(screen.getByRole("button", { name: "スタンバイに戻る" })).toBeTruthy()
  })
})

// 見えている画面の上下左右の中央に重ね、スクロールに流されず、下の操作を奪わない（#3361・#3442）。
const expectCenteredOverlay = (name: string) => {
  const heading = screen.getByRole("heading", { name })
  const overlay = heading.closest("[data-meeting-progress-overlay]")
  expect(overlay).toBeTruthy()
  expect(overlay!.closest("[data-scroll-viewport]")).toBeNull()
  expect(overlay!.className.split(" ")).toEqual(expect.arrayContaining([
    "absolute", "inset-0", "flex", "items-center", "justify-center", "pointer-events-none",
  ]))
  expect(overlay!.parentElement!.className.split(" ")).toContain("relative")
  expect(heading.closest('[role="status"]')!.className).toMatch(/\bbg-background\//)
}

describe("ShepherdPane の終了後の処理詳細（#522）", () => {
  const heading = () => screen.queryByRole("heading", { name: "会議の終了処理中です" })

  it("聞き取り中は出さず、「終了」を押した後は強制終了と並べて出す", () => {
    sessionMock.current = generatingSession({ phase: "live", stopRequested: false })
    const { rerender } = renderPane()
    expect(heading()).toBeNull()

    sessionMock.current = generatingSession({ phase: "live", stopRequested: true })
    rerender(paneTree())
    expect(heading()).toBeNull()
    expect(screen.getByText("会議を終了中")).toBeTruthy()
    const kill = screen.getByRole("button", { name: "強制終了" })
    expect(kill.closest("[data-meeting-progress-overlay]")).toBeNull()
    fireEvent.click(kill)
    expect(killMock).toHaveBeenCalledWith("listen-1", "force_button")
  })

  it("再検出した停止中の会議には工程と戻るだけを表示し、強制終了を許可しない", () => {
    sessionMock.current = generatingSession({ phase: "live", stopRequested: true, rediscovered: true })
    renderPane()
    expect(screen.getByText("会議を終了中")).toBeTruthy()
    expect(screen.getByRole("button", { name: "戻る" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "強制終了" })).toBeNull()
  })

  it("文字起こしの進捗が未取得でも工程と強制終了を表示する", () => {
    sessionMock.current = generatingSession({ postStep: "transcription" })
    renderPane()
    expect(heading()).toBeNull()
    expect(screen.getByText("文字起こし中")).toBeTruthy()
    expect(screen.getByText("会議後の処理")).toBeTruthy()
    const kill = screen.getByRole("button", { name: "強制終了" })
    expect(kill.closest("[data-meeting-progress-overlay]")).toBeNull()
    fireEvent.click(kill)
    expect(screen.getByRole("alertdialog")).toBeTruthy()
  })

  it("議事録を書いた後は保存済みと表示する", () => {
    sessionMock.current = generatingSession({ postStep: "done", minutes: { path: "", text: "# 議事録" } })
    renderPane()
    expect(heading()).toBeNull()
    expect(screen.getByText("議事録ができました")).toBeTruthy()
  })

  it("正常に終わったら消えて完了画面に進む", () => {
    sessionMock.current = generatingSession({ postStep: "done", processExited: true, minutes: { path: "", text: "# 議事録" } })
    renderPane()
    expect(heading()).toBeNull()
    expect(screen.getByRole("button", { name: "スタンバイに戻る" })).toBeTruthy()
  })

  it.each([
    ["会議後の処理の失敗", { errorMsg: "議事録の生成に失敗しました" }],
    ["聞き取り中の失敗", { phase: "live" as const, errorMsg: "議事録の生成に失敗しました" }],
    ["失敗の終端", { phase: "failed" as const, processExited: true, errorMsg: "議事録の生成に失敗しました" }],
  ])("%sでは消えてエラーを見せる", (_label, overrides) => {
    sessionMock.current = generatingSession(overrides)
    renderPane()
    expect(heading()).toBeNull()
    expect(screen.getByText("議事録の生成に失敗しました")).toBeTruthy()
  })
})

describe("ShepherdPane の開始処理中の見出し（#3442）", () => {
  const starting = () => screen.queryByRole("heading", { name: "会議の開始処理中です" })
  const stopping = () => screen.queryByRole("heading", { name: "会議の終了処理中です" })
  const startingSession = (overrides: Partial<ListenSession> = {}) =>
    generatingSession({ phase: "live", liveStatus: "starting", stopRequested: false, ...overrides })

  it("開始直後は見出しを中央に出し、下の「終了」を押せる", () => {
    sessionMock.current = startingSession()
    renderPane()
    expectCenteredOverlay("会議の開始処理中です")
    expect(stopping()).toBeNull()
    const end = screen.getByRole("button", { name: "終了" })
    expect(end.closest("[data-meeting-progress-overlay]")).toBeNull()
    fireEvent.click(end)
    expect(stopMock).toHaveBeenCalledWith("listen-1", "end_button")
  })

  it("録音が始まったら消える", () => {
    sessionMock.current = startingSession()
    const { rerender } = renderPane()
    expect(starting()).toBeTruthy()
    sessionMock.current = startingSession({ liveStatus: "listening" })
    rerender(paneTree())
    expect(starting()).toBeNull()
  })

  it("開始処理中に「終了」を押したら開始・終了の見出しを出さない", () => {
    sessionMock.current = startingSession({ stopRequested: true })
    renderPane()
    expect(starting()).toBeNull()
    expect(stopping()).toBeNull()
  })

  it("エラーでは消えてエラーを見せる", () => {
    sessionMock.current = startingSession({ errorMsg: "起動に失敗しました" })
    renderPane()
    expect(starting()).toBeNull()
    expect(screen.getByText("起動に失敗しました")).toBeTruthy()
  })

  it("音声の取得に失敗したら消えて失敗の欄を見せる", () => {
    sessionMock.current = startingSession({
      audioInputs: { onsite: "failed", remote: "waiting" },
      audioFailures: { onsite: "デバイスが見つかりません" },
    })
    renderPane()
    expect(starting()).toBeNull()
    expect(screen.getByRole("alert").textContent).toContain("デバイスが見つかりません")
  })
})

describe("ShepherdPane の議事録の表示名（#2493）", () => {
  it("保存先のない会議後本文は押した時だけ読み取り専用ポップアップで開く", async () => {
    sessionMock.current = generatingSession({ processExited: true, minutes: { path: "", text: "# 会議後の本文" } })
    renderPane()
    expect(screen.queryByRole("dialog")).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "議事録" }))
    expect(await screen.findByRole("dialog")).toBeTruthy()
    expect(screen.getByText(/会議後の本文/)).toBeTruthy()
    expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
  })

  it("Windows の絶対パス（\\ 区切り）でも、議事録のファイル名だけを表示する", () => {
    sessionMock.current = generatingSession({
      processExited: true,
      minutes: { path: "C:\\Users\\me\\proj\\1_Communication\\Minutes\\20261020_1626_定例.md", text: "# 議事録" },
    })
    renderPane()

    expect(screen.getByText("20261020_1626_定例.md")).toBeTruthy()
  })

  it("Windows の絶対パス（\\ 区切り）でも、プロジェクト配下の議事録として読み書きできる形で開く", async () => {
    const winProject = "C:\\Users\\me\\proj"
    sessionMock.current = generatingSession({
      projectDir: winProject,
      processExited: true,
      minutes: { path: `${winProject}\\1_Communication\\Minutes\\20261020_1626_定例.md`, text: "# 議事録" },
    })
    renderPane()

    // 読み取り専用の表示（本文をそのまま見せる）ではなく、プロジェクトのファイルとして読む。
    fireEvent.click(screen.getByRole("button", { name: "20261020_1626_定例.md" }))
    await waitFor(() =>
      expect(vi.mocked(readProjectFile)).toHaveBeenCalledWith(winProject, "1_Communication/Minutes/20261020_1626_定例.md")
    )
  })
})

const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>
