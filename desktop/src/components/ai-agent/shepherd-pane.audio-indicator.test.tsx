import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #2601: 会議中画面の音源インジケータ。話すと光り、黙ると灰色で止まり、途切れ・失敗は色で出す。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"
import type { ListenSession } from "@/hooks/useListenSession"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { appendAppLog } from "@/lib/app-log"

const PROJECT = "/proj/a"
window.HTMLElement.prototype.scrollIntoView = vi.fn()

const { sessionMock, killMock, stopMock, startMock } = vi.hoisted(() => ({
  sessionMock: { current: null as ListenSession | null },
  killMock: vi.fn(),
  stopMock: vi.fn(),
  startMock: vi.fn(),
}))

const { leadMock, listMinutesMock, readMock } = vi.hoisted(() => ({
  leadMock: vi.fn(),
  listMinutesMock: vi.fn(async (): Promise<{ name: string; relPath: string }[]> => []),
  readMock: vi.fn(async (_dir: string, path: string) => `本文: ${path}`),
}))
vi.mock("@/lib/app-log", () => ({ appendAppLog: vi.fn(async () => {}), recordAppDiagnostic: vi.fn() }))

vi.mock('@/lib/user-settings', () => ({
  // モデルの選択（#2993）はこの画面の検査の外。whisper を使わない PC として出さない。
  getTranscriptionInUse: vi.fn(async () => []),
  getDelayedTranscription: vi.fn(async () => ({ minutes: 0, maxMinutes: 60 })),
}))

vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: PROJECT }),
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
  runShepherdLead: leadMock,
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
  // 開始前カードの言語トグルの既定（#1732）。lib の実定数と同値。
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    listMinutes: listMinutesMock,
    readProjectFile: readMock,
    writeProjectFile: vi.fn(async () => {}),
  })
})

/** 議事録生成中（post かつ議事録・エラー未着）のセッション。 */
const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>

function OpenCorrection() {
  const { focus } = useWorkspaceFocus()
  return <button onClick={() => void focus(PROJECT, "meeting", {
    kind: "minutes-correction", chatKey: "1_Communication/Minutes/old.md",
  })}>修正作業を開く</button>
}

const liveSession = (overrides: Partial<ListenSession> = {}): ListenSession => ({
  id: "listen-1",
  projectDir: PROJECT,
  projectName: "ProjA",
  phase: "live",
  liveStatus: "listening",
  audioInputs: { onsite: "active", remote: "silent" },
  audioInputAt: { onsite: Date.now(), remote: Date.now() },
  statusLine: null,
  errorMsg: null,
  transcript: [],
  rootQuestion: null,
  startedAt: Date.now(),
  stopRequested: false,
  minutes: null,
  processExited: false,
  warnings: [],
  ...overrides,
})

const renderPane = () =>
  render(
    <WorkspaceFocusProvider><MinutesJobProvider><PostMeetingExtrasProvider>
    <MinutesCorrectChatProvider>
      <AgentRunsProvider>
        <OpenCorrection />
        <ShepherdPane />
      </AgentRunsProvider>
    </MinutesCorrectChatProvider>
    </PostMeetingExtrasProvider></MinutesJobProvider></WorkspaceFocusProvider>
  )

afterEach(() => {
  cleanup()
  sessionMock.current = null
  localStorage.removeItem("doggies:shepherd-correct:sessions-v1")
  vi.clearAllMocks()
  listMinutesMock.mockResolvedValue([])
})

describe("#3353 共通Markdownプレビューへの移行", () => {
  it("次回会議の準備を共通プレビューで読み、閉じて会議前に戻る", async () => {
    leadMock.mockReturnValueOnce({ promise: Promise.resolve("準備した本文"), cancel: vi.fn() })
    renderPane()
    fireEvent.click(await screen.findByRole("button", { name: "次回会議の準備" }))
    expect(await screen.findByText("準備した本文")).toBeTruthy()
    expect(screen.getAllByRole("button", { name: "Close" })).toHaveLength(1)
    expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(screen.getByRole("button", { name: "次回会議の準備" })).toBeTruthy()
    expect(appendAppLog).toHaveBeenCalledWith(expect.stringContaining("closed by user: 1_Communication/LEADER.md (source: shepherd-lead)"))
  })

  it("会議中に2件を順に読み、閉じると一覧へ戻り会議は継続する", async () => {
    sessionMock.current = liveSession()
    listMinutesMock.mockResolvedValue([{ name: "一件目.md", relPath: "1_Communication/Minutes/一件目.md" }, { name: "二件目.md", relPath: "1_Communication/Minutes/二件目.md" }])
    renderPane()
    fireEvent.click(await screen.findByRole("button", { name: "議事録" }))
    for (const name of ["一件目.md", "二件目.md"]) {
      fireEvent.click(await screen.findByRole("button", { name }))
      expect(await screen.findByText(`本文: 1_Communication/Minutes/${name}`)).toBeTruthy()
      expect(screen.getAllByRole("dialog")).toHaveLength(1)
      expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
      fireEvent.click(screen.getByRole("button", { name: "Close" }))
      expect(await screen.findByRole("heading", { name: "過去の議事録" })).toBeTruthy()
    }
    expect(stopMock).not.toHaveBeenCalled()
    expect(killMock).not.toHaveBeenCalled()
    expect(appendAppLog).toHaveBeenCalledWith(expect.stringContaining("closed by user: 1_Communication/Minutes/二件目.md (source: shepherd-past-minutes)"))
  })

  it("過去議事録が読めなくても閉じて一覧へ戻れる", async () => {
    sessionMock.current = liveSession()
    listMinutesMock.mockResolvedValue([{ name: "失敗.md", relPath: "1_Communication/Minutes/失敗.md" }])
    readMock.mockRejectedValueOnce(new Error("denied"))
    renderPane()
    fireEvent.click(await screen.findByRole("button", { name: "議事録" }))
    fireEvent.click(await screen.findByRole("button", { name: "失敗.md" }))
    expect(await screen.findByText("ファイルを読み込めませんでした。")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(await screen.findByRole("button", { name: "失敗.md" })).toBeTruthy()
    expect(appendAppLog).toHaveBeenCalledWith(expect.stringContaining("source: shepherd-past-minutes"))
    expect(appendAppLog).toHaveBeenCalledWith(expect.stringContaining("action=read outcome=failed"))
  })

  it("準備の生成に失敗したらモーダルを開かず、失敗理由を表示する", async () => {
    leadMock.mockImplementationOnce(() => ({ promise: Promise.reject(new Error("fixture lead failed")), cancel: vi.fn() }))
    renderPane()
    fireEvent.click(await screen.findByRole("button", { name: "次回会議の準備" }))
    expect(await screen.findByText(/lead 失敗: fixture lead failed/)).toBeTruthy()
    expect(screen.queryByRole("dialog")).toBeNull()
  })
})

const indicator = (label: string) => document.querySelector<HTMLElement>(`[aria-label^="${label}: "]`)
const animated = (el: HTMLElement | null) => el?.querySelectorAll(".motion-safe\\:animate-audio-bar").length ?? 0
const headerDot = () => screen.getByText("録音中", { selector: "span" }).querySelector("span")

describe("ShepherdPane の音源インジケータ（#2601）", () => {
  it("#2820: 会話が無い作業先は別の議事録として開かない", async () => {
    sessionMock.current = liveSession()
    renderPane()
    fireEvent.click(screen.getByText("修正作業を開く"))
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(screen.getByText("録音中", { selector: "span" })).toBeTruthy()
  })
  it("#2820: 会議を聞き取り中でも作業行の修正会話を重ね、閉じると会議へ戻る", async () => {
    sessionMock.current = liveSession()
    localStorage.setItem("doggies:shepherd-correct:sessions-v1", JSON.stringify({
      [`${PROJECT}::1_Communication/Minutes/old.md`]: {
        minutesRelPath: "1_Communication/Minutes/renamed.md", sessionId: "resume-1",
      },
    }))
    renderPane()
    expect(screen.getByText("録音中", { selector: "span" })).toBeTruthy()
    fireEvent.click(screen.getByText("修正作業を開く"))
    expect(await screen.findByRole("dialog", { name: "1_Communication/Minutes/renamed.md" })).toBeTruthy()
    expect(screen.getByPlaceholderText(/シェパードに議事録の修正を依頼/)).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(screen.getByText("録音中", { selector: "span" })).toBeTruthy()
    fireEvent.click(screen.getByText("修正作業を開く"))
    expect(await screen.findByRole("dialog", { name: "1_Communication/Minutes/renamed.md" })).toBeTruthy()
    expect(stopMock).not.toHaveBeenCalled()
    expect(killMock).not.toHaveBeenCalled()
  })
  it("AC-1: 話している音源だけが緑で揺れ、黙っている PC 音声は灰色の「静か」", () => {
    sessionMock.current = liveSession()
    renderPane()
    const mic = indicator("マイク")
    expect(mic?.dataset.state).toBe("active")
    expect(mic?.getAttribute("aria-label")).toBe("マイク: 入力あり")
    expect(animated(mic)).toBe(3)
    const pc = indicator("PC音声")
    expect(pc?.dataset.state).toBe("silent")
    expect(pc?.getAttribute("aria-label")).toBe("PC音声: 静か")
    expect(animated(pc)).toBe(0)
    expect(pc?.className).not.toMatch(/amber|(^| )text-destructive/)
  })

  it("AC-2: 3 秒前の active は止まり、7 秒前なら黄の「入力が途切れています」", () => {
    sessionMock.current = liveSession({ audioInputAt: { onsite: Date.now() - 3000, remote: Date.now() } })
    renderPane()
    expect(indicator("マイク")?.dataset.state).toBe("silent")
    expect(animated(indicator("マイク"))).toBe(0)
    cleanup()
    sessionMock.current = liveSession({ audioInputAt: { onsite: Date.now() - 7000, remote: Date.now() } })
    renderPane()
    const mic = indicator("マイク")
    expect(mic?.dataset.state).toBe("stalled")
    expect(mic?.getAttribute("aria-label")).toBe("マイク: 入力が途切れています")
    expect(mic?.className).toMatch(/amber/)
  })

  it("AC-3: 取得失敗は赤で警告欄も残り、未着は両方とも黄の「入力待ち」", () => {
    sessionMock.current = liveSession({
      audioInputs: { onsite: "active", remote: "failed" },
      audioFailures: { remote: "画面収録の権限がありません" },
    })
    renderPane()
    const pc = indicator("PC音声")
    expect(pc?.dataset.state).toBe("failed")
    expect(pc?.getAttribute("aria-label")).toBe("PC音声: 取得失敗")
    expect(pc?.className).toMatch(/(^| )text-destructive/)
    expect(screen.getByRole("alert").textContent).toContain("PC音声を取得できていません")
    cleanup()
    sessionMock.current = liveSession({ audioInputs: { onsite: "waiting", remote: "waiting" }, audioInputAt: {} })
    renderPane()
    for (const label of ["マイク", "PC音声"]) {
      expect(indicator(label)?.dataset.state).toBe("waiting")
      expect(indicator(label)?.getAttribute("aria-label")).toBe(`${label}: 入力待ち`)
      expect(indicator(label)?.className).toMatch(/amber/)
    }
  })

  it("AC-4: join は「会議音声」のインジケータ 1 つだけ", () => {
    sessionMock.current = liveSession({
      joinUrl: "https://teams.microsoft.com/l/meetup-join/x",
      audioInputs: { meeting: "active" },
      audioInputAt: { meeting: Date.now() },
    })
    renderPane()
    expect(document.querySelectorAll("[data-state][aria-label]")).toHaveLength(1)
    expect(indicator("会議音声")?.dataset.state).toBe("active")
    expect(indicator("マイク")).toBeNull()
    expect(indicator("PC音声")).toBeNull()
  })

  it("AC-5: ヘッダの点は、今入力がある音源があるときだけ点滅する", () => {
    sessionMock.current = liveSession({ audioInputs: { onsite: "silent", remote: "silent" } })
    renderPane()
    expect(headerDot()?.className).not.toContain("animate-pulse")
    cleanup()
    sessionMock.current = liveSession()
    renderPane()
    expect(headerDot()?.className).toContain("animate-pulse")
  })
})

it.each(["入室許可を待っています。主催者に承認を依頼してください", "入室しました。音声は未受信です。相手に発話を依頼してください"])("参加中の案内と終了操作を両立する %s", (joinProgress) => {
  sessionMock.current = liveSession({ liveStatus: "starting", joinProgress, audioInputs: { meeting: "waiting" } })
  renderPane()
  expect(screen.getByRole("heading", { name: joinProgress })).toBeTruthy()
  expect(screen.getByRole("button", { name: "終了" }).closest("[data-meeting-progress-overlay]")).toBeNull()
})
