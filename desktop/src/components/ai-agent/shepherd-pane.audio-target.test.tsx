import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #45: PC音声で録っている対象をインジケータの横に出し、届いていないときは出力先をそろえる案内を出す。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"
import type { ListenSession } from "@/hooks/useListenSession"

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
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
  // 開始前カードの言語トグルの既定（#1732）。lib の実定数と同値。
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", () => ({
  listMinutes: vi.fn(async () => []),
  readProjectFile: vi.fn(async () => ""),
  writeProjectFile: vi.fn(async () => {}),
}))

/** 議事録生成中（post かつ議事録・エラー未着）のセッション。 */
const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>

const liveSession = (overrides: Partial<ListenSession> = {}): ListenSession => ({
  id: "listen-1",
  projectDir: PROJECT,
  projectName: "ProjA",
  phase: "live",
  liveStatus: "listening",
  audioInputs: { onsite: "active", remote: "waiting" },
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
    <MinutesJobProvider><PostMeetingExtrasProvider>
    <MinutesCorrectChatProvider>
      <AgentRunsProvider>
        <ShepherdPane />
      </AgentRunsProvider>
    </MinutesCorrectChatProvider>
    </PostMeetingExtrasProvider></MinutesJobProvider>
  )

afterEach(() => {
  cleanup()
  sessionMock.current = null
  vi.clearAllMocks()
})

describe("ShepherdPane の PC音声の録音対象と案内（#45）", () => {
  it("すべてのアプリを録っているとき、インジケータの横に「すべてのアプリ」と出す", () => {
    sessionMock.current = liveSession({ audioTargets: { remote: { mode: "process", name: null } } })
    renderPane()
    expect(screen.getByTestId("audio-target-remote").textContent).toBe("· すべてのアプリ")
    expect(screen.getByLabelText("PC音声: 入力待ち (録音対象: すべてのアプリ)")).toBeTruthy()
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("機器 1 台を録っていて届かないとき、機器名と出力先をそろえる案内を出す", () => {
    const target = { mode: "device" as const, name: "LG ULTRAWIDE (HD Audio Driver for Display Audio)" }
    sessionMock.current = liveSession({ audioTargets: { remote: target }, audioInputs: { onsite: "active", remote: "missing" } })
    renderPane()
    expect(screen.getByTestId("audio-target-remote").textContent).toBe("· LG ULTRAWIDE (HD Audio Driver for Display Audio)")
    expect(screen.getByLabelText("PC音声: 届いていません (録音対象: LG ULTRAWIDE (HD Audio Driver for Display Audio))")).toBeTruthy()
    const alert = screen.getByRole("alert")
    expect(alert.textContent).toBe(
      "PC音声が届いていません。会議アプリのスピーカーと Windows の出力先（LG ULTRAWIDE (HD Audio Driver for Display Audio)）が違う可能性があります。" +
      "Teams の設定 → デバイス → スピーカーを LG ULTRAWIDE (HD Audio Driver for Display Audio) にそろえてください"
    )
  })

  it("すべてのアプリを録っていて届かないとき、音が出ているかを確かめる案内を出す", () => {
    const target = { mode: "process" as const, name: null }
    sessionMock.current = liveSession({ audioTargets: { remote: target }, audioInputs: { onsite: "active", remote: "missing" } })
    renderPane()
    expect(screen.getByRole("alert").textContent).toBe("PC音声が届いていません。会議アプリの音が出ているか（ミュート・音量）を確認してください")
  })

  it("届いていない間は、最後の入力から時間が経っても「途切れ」に変えない", () => {
    const target = { mode: "device" as const, name: "LG ULTRAWIDE" }
    sessionMock.current = liveSession({
      audioTargets: { remote: target },
      audioInputs: { onsite: "active", remote: "missing" },
      audioInputAt: { onsite: Date.now(), remote: Date.now() - 60_000 },
    })
    renderPane()
    expect(screen.getByLabelText("PC音声: 届いていません (録音対象: LG ULTRAWIDE)")).toBeTruthy()
    expect(screen.getByRole("alert")).toBeTruthy()
  })

  it("対象が届かない収音（macOS）では何も足さない", () => {
    sessionMock.current = liveSession()
    renderPane()
    expect(screen.queryByTestId("audio-target-remote")).toBeNull()
    expect(screen.queryByRole("alert")).toBeNull()
  })
})

describe("ShepherdPane の両方の無音の案内（#345）", () => {
  it("マイクにも PC 音声にも音が無いとき、ミュートとヘッドセットを確かめる案内を出し、statusLine があっても残す", () => {
    sessionMock.current = liveSession({
      audioInputs: { onsite: "silent", remote: "silent" },
      audioInputsSilent: true,
      statusLine: "audio source: ready",
    })
    renderPane()
    expect(screen.getByTestId("audio-inputs-silent").textContent).toBe(
      "マイクにもPC音声にも音が届いていません。マイクのミュートと、会議の音がこの PC から出ているか（ヘッドセットで聞いていないか）を確認してください"
    )
  })

  it("案内が下がっていれば何も出さない", () => {
    sessionMock.current = liveSession({ audioInputs: { onsite: "active", remote: "silent" }, audioInputsSilent: false })
    renderPane()
    expect(screen.queryByTestId("audio-inputs-silent")).toBeNull()
  })
})
