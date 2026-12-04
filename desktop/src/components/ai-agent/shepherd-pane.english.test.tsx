import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #2579: 会議の状態（入力状態・ライブ文字起こし・状態バッジ）が英語表示で英語になる。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { applyLanguage } from "@/lib/i18n"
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
  audioInputs: { onsite: "active", remote: "failed" },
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

beforeEach(() => applyLanguage("en"))
afterEach(() => {
  applyLanguage("ja")
  cleanup()
  sessionMock.current = null
  vi.clearAllMocks()
})

const statusText = () => screen.getByLabelText("Meeting status").textContent ?? ""

describe("ShepherdPane の会議の状態を英語で出す（#2579）", () => {
  it("AC-1: 入力状態の 5 通りが英語になる", () => {
    const now = Date.now()
    sessionMock.current = liveSession({
      audioInputs: { onsite: "active", remote: "silent", meeting: "failed", extra: "unknown" as never, stale: "active" },
      audioInputAt: { onsite: now, remote: now, meeting: now, extra: now, stale: now - 60_000 },
    })
    renderPane()
    const text = statusText()
    for (const word of ["Receiving input", "Quiet", "Could not retrieve", "Waiting for input", "Input interrupted"]) {
      expect(text).toContain(word)
    }
    // #2601: 音源インジケータの読み上げ名も英語になる。
    expect(screen.getByLabelText("Microphone: Receiving input")).toBeTruthy()
    expect(screen.getByLabelText("PC audio: Quiet")).toBeTruthy()
    for (const word of ["入力あり", "静か", "取得失敗", "入力待ち", "入力が途切れています"]) expect(text).not.toContain(word)
  })

  it("#3185: 会議中の文字起こしの行、助言の ON/OFF の行、助言のタイムラインは出ない", () => {
    sessionMock.current = liveSession({ audioInputs: {}, rootQuestion: "What is the decision today?" })
    renderPane()
    expect(screen.getByText(/What is the decision today\?/)).toBeTruthy() // 論点（pre-meeting）は残る
    expect(screen.queryByText(/Advice appears here|助言がここに流れます/)).toBeNull()
    expect(screen.queryByText(/Live transcription/)).toBeNull()
    expect(screen.queryByText(/アドバイスはOFF|Advice during the meeting is OFF/)).toBeNull()
    expect(screen.queryByText(/Advice during meetings|会議中のアドバイス/)).toBeNull()
  })

  it("AC-7: 状態バッジが英語になる", () => {
    sessionMock.current = liveSession({ audioInputs: { onsite: "active" }, audioInputAt: { onsite: Date.now() } })
    renderPane()
    expect(screen.getByText("Recording", { selector: "span" })).toBeTruthy()
    cleanup()
    sessionMock.current = liveSession({ audioInputs: {}, audioInputAt: {} })
    renderPane()
    expect(screen.getByText("Checking input")).toBeTruthy()
  })

  it("AC-4: 日本語表示の文言は変わらない", () => {
    applyLanguage("ja")
    sessionMock.current = liveSession({ audioInputs: { onsite: "active", remote: "silent" } })
    renderPane()
    const text = screen.getByLabelText("会議の状態").textContent ?? ""
    expect(screen.getByLabelText("マイク: 入力あり")).toBeTruthy()
    expect(screen.getByLabelText("PC音声: 静か")).toBeTruthy()
    expect(text).not.toContain("ライブ文字起こし")
  })
})
