import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #59: 依存パックの run はモデルと plugin を同じ run で入れる。plugin が 1 つ断られただけで
// 会議を始められなくならないこと（モデルが入っていれば始められる）と、モデルの失敗では従来どおり
// 始められないことを、ペインを実描画して固定する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"
import type { SetupState } from "@/lib/setup"

const PROJECT = "/proj/a"

const { setupMock } = vi.hoisted(() => ({
  setupMock: { current: { phase: "completed", assets: {} } as SetupState },
}))

vi.mock("@/lib/user-settings", () => ({
  getTranscriptionInUse: vi.fn(async () => []),
  getDelayedTranscription: vi.fn(async () => ({ minutes: 0, defaultOnMinutes: 30, maxMinutes: 120 })),
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: PROJECT }),
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))
vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({ states: { shepherd: setupMock.current }, consentGiven: true, giveConsent: vi.fn() }),
}))
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))
vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({
    sessions: {},
    liveSession: null,
    generatingSessions: [],
    start: vi.fn(),
    stop: vi.fn(),
    kill: vi.fn(),
    clear: vi.fn(),
  }),
}))
vi.mock("@/hooks/useDobermanChat", () => ({ useDobermanChat: () => ({ jobs: {} }) }))
vi.mock("@/hooks/useProjects", () => ({ useProjects: () => ({ projects: [{ name: "ProjA", path: PROJECT }] }) }))
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
vi.mock("@/lib/shepherd", () => ({
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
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

const ShepherdPane = () => <PaneLayoutProvider><PaneTestShepherdPane /></PaneLayoutProvider>

const renderPane = () =>
  render(
    <MinutesJobProvider><PostMeetingExtrasProvider>
      <MinutesCorrectChatProvider>
        <AgentRunsProvider>
          <ShepherdPane />
        </AgentRunsProvider>
      </MinutesCorrectChatProvider>
    </PostMeetingExtrasProvider></MinutesJobProvider>,
  )

const listenButton = () => screen.getByRole("button", { name: /この場の会議を聴く/ }) as HTMLButtonElement
const FAILED_NOTICE = "音声認識アセットのセットアップに失敗しました。再起動して再試行してください。"

afterEach(() => {
  cleanup()
  setupMock.current = { phase: "completed", assets: {} }
})

describe("ShepherdPane の準備状況と依存パックの plugin（#59）", () => {
  it("モデルは入り plugin だけ断られた run でも、会議を始められる", () => {
    setupMock.current = {
      phase: "failed",
      assets: {
        "onnx:haas-ja-v1.5-int8": { status: "completed" },
        "plugin:foo@1.0": { status: "failed", error: "pack_name_mismatch" },
      },
    }
    renderPane()
    expect(listenButton().disabled).toBe(false)
    expect(screen.queryByText(FAILED_NOTICE)).toBeNull()
  })

  it("モデルが入らなかった run では、従来どおり会議を始められない", () => {
    setupMock.current = {
      phase: "failed",
      assets: {
        "onnx:haas-ja-v1.5-int8": { status: "failed", error: "依存パックにモデルのファイルがありません" },
        "plugin:foo@1.0": { status: "completed" },
      },
    }
    renderPane()
    expect(listenButton().disabled).toBe(true)
    expect(screen.getByText(FAILED_NOTICE)).toBeTruthy()
  })
})
