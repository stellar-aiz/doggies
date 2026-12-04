import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #2570: listen の音源が取れなくなったら、理由つきの警告を会議中ずっと出し続ける。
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

afterEach(() => {
  cleanup()
  sessionMock.current = null
  vi.clearAllMocks()
})

describe("ShepherdPane の収音失敗の警告（#2570）", () => {
  it("取得できなかった音源と理由を会議の状態欄に出し続ける", () => {
    sessionMock.current = liveSession({
      audioFailures: { remote: "[systap] error: invalid --stt-backend: pcm (expected: whisper|native)" },
      statusLine: "audio source: ready",
    })
    renderPane()
    const alert = screen.getByRole("alert")
    expect(alert.textContent).toContain("PC音声を取得できていません: [systap] error: invalid --stt-backend: pcm")
    expect(screen.getByLabelText("PC音声: 取得失敗")).toBeTruthy()
  })

  it("失敗が無ければ警告を出さない", () => {
    sessionMock.current = liveSession({ audioInputs: { onsite: "active", remote: "active" } })
    renderPane()
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByText(/取得できていません/)).toBeNull()
  })
})
