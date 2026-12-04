import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #2931: 別の処理（listen の会議後処理・CLI 直実行の作り直し）が持っている録音は「議事録化を実行」を
// 押せず、押した事実は applog に残る。処理中かどうかは list-recordings の `busy`（#2893 のロックを
// 一瞬取って確かめた結果）が正で、desktop の状態（provider）では判定しない。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { DoggiesEnvelope } from "@/lib/doggies"
import type { Recording } from "@/lib/shepherd"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"

const PROJECT_A = "/proj/a"
const PROJECT_B = "/proj/b"
const SESSION_TS = "20261030-110922"

const { activeMock } = vi.hoisted(() => ({ activeMock: { current: { name: "ProjA", path: "/proj/a" } } }))

vi.mock("@/components/layout", () => ({
  useActiveProject: () => activeMock.current,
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
  useListenSession: () => ({ sessions: {}, liveSession: null, start: vi.fn(), stop: vi.fn(), kill: vi.fn(), clear: vi.fn() }),
}))
vi.mock("@/hooks/useDobermanChat", () => ({ useDobermanChat: () => ({ jobs: {} }) }))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({ projects: [{ name: "ProjA", path: PROJECT_A }, { name: "ProjB", path: PROJECT_B }] }),
}))
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
const { resultMock } = vi.hoisted(() => ({ resultMock: vi.fn(async () => false) }))
vi.mock("@/lib/recording-result", () => ({ recordingHasMinutes: resultMock }))

// applog（#2931 の観測点）。押した事実の記録だけを数える。
const { recordDiagnosticMock } = vi.hoisted(() => ({ recordDiagnosticMock: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: vi.fn(async () => {}), recordAppDiagnostic: recordDiagnosticMock }))

// list-recordings の返答はテストが差し替える（busy の正はここ）。regenerate は onEvent を握って終端を撃つ。
const { listRecordingsMock, runRegenerateMock, emitters, recordingsRef } = vi.hoisted(() => {
  const emitters: { onEvent?: (e: DoggiesEnvelope) => void } = {}
  const recordingsRef: { current: Recording[] } = { current: [] }
  return {
    emitters,
    recordingsRef,
    listRecordingsMock: vi.fn(async () => recordingsRef.current),
    runRegenerateMock: vi.fn((options: { onEvent: (e: DoggiesEnvelope) => void }) => {
      emitters.onEvent = options.onEvent
      return { cancel: vi.fn() }
    }),
  }
})
vi.mock("@/lib/shepherd", () => ({
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: runRegenerateMock,
  runIngest: vi.fn(),
  listRecordings: listRecordingsMock,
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

const recording = (over: Partial<Recording> = {}): Recording => ({
  sessionTs: SESSION_TS,
  transcriptBytes: 12,
  preview: "録音の冒頭",
  audioFile: null,
  minutesRel: null,
  busy: false,
  ...over,
})

const tree = () => (
  <PaneLayoutProvider>
    <MinutesJobProvider>
      <PostMeetingExtrasProvider>
        <MinutesCorrectChatProvider>
          <AgentRunsProvider>
            <ShepherdPane />
          </AgentRunsProvider>
        </MinutesCorrectChatProvider>
      </PostMeetingExtrasProvider>
    </MinutesJobProvider>
  </PaneLayoutProvider>
)
const settle = () => act(async () => await Promise.resolve())
const regenerateRequests = () =>
  recordDiagnosticMock.mock.calls.filter(([fields]) => (fields as { event: string }).event === "regenerate_requested")
// 左レールの録音項目（表示は formatSessionTs の「MM/DD HH:MM」）。
const railItem = () => screen.getByRole("button", { name: new RegExp(`${SESSION_TS}|10/30 11:09`) })
const executeButton = () => screen.getByRole("button", { name: "議事録化を実行" }) as HTMLButtonElement

async function openRecording(user: ReturnType<typeof userEvent.setup>) {
  await user.click(railItem())
}

afterEach(() => {
  cleanup()
  emitters.onEvent = undefined
  activeMock.current = { name: "ProjA", path: PROJECT_A }
  recordingsRef.current = []
  vi.clearAllMocks()
  vi.useRealTimers()
  resultMock.mockResolvedValue(false)
})

describe("会議後処理中の録音は押せない（#2931）", () => {
  it("成功までロックを確認せず、成功後に一覧と選択を更新する", async () => {
    recordingsRef.current = [recording({ busy: true })]
    vi.useFakeTimers()
    render(tree())
    await settle()
    fireEvent.click(railItem())
    const before = listRecordingsMock.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(listRecordingsMock).toHaveBeenCalledTimes(before)
    expect(resultMock).toHaveBeenCalledWith(PROJECT_A, SESSION_TS)
    recordingsRef.current = [recording({ minutesRel: '1_Communication/Minutes/a.md' })]
    resultMock.mockResolvedValue(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(listRecordingsMock).toHaveBeenCalledTimes(before + 1)
    expect(screen.queryByText(/未議事録の記録 ·/)).toBeNull()
  })

  it("手動更新で議事録済みの選択を閉じる", async () => {
    recordingsRef.current = [recording({ busy: true })]
    const user = userEvent.setup()
    render(tree())
    await settle()
    await openRecording(user)
    recordingsRef.current = [recording({ minutesRel: '1_Communication/Minutes/a.md' })]
    await user.click(screen.getByRole("button", { name: "更新" }))
    await settle()
    expect(screen.queryByText(/未議事録の記録 ·/)).toBeNull()
  })

  it("確認中に画面が破棄されると結果を反映しない", async () => {
    recordingsRef.current = [recording({ busy: true })]
    vi.useFakeTimers()
    let resolveResult!: (value: boolean) => void
    resultMock.mockImplementationOnce(() => new Promise((resolve) => { resolveResult = resolve }))
    const { unmount } = render(tree())
    await settle()
    const before = listRecordingsMock.mock.calls.length
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    unmount()
    await act(async () => { resolveResult(true); await Promise.resolve() })
    expect(listRecordingsMock).toHaveBeenCalledTimes(before)
  })

  it("プロジェクトを切り替えると前の確認結果を反映しない", async () => {
    recordingsRef.current = [recording({ busy: true })]
    vi.useFakeTimers()
    let resolveResult!: (value: boolean) => void
    resultMock.mockImplementationOnce(() => new Promise((resolve) => { resolveResult = resolve }))
    const { rerender } = render(tree())
    await settle()
    await act(async () => { vi.advanceTimersByTime(30_000); await Promise.resolve() })
    activeMock.current = { name: "ProjB", path: PROJECT_B }
    recordingsRef.current = []
    rerender(tree())
    await settle()
    const before = listRecordingsMock.mock.calls.length
    await act(async () => { resolveResult(true); await Promise.resolve() })
    expect(listRecordingsMock).toHaveBeenCalledTimes(before)
  })
  it("AC-3: busy の録音を選ぶと「会議後処理中」の案内が出て「議事録化を実行」が無効。レールは生成中表示", async () => {
    recordingsRef.current = [recording({ busy: true })]
    const user = userEvent.setup()
    render(tree())
    await settle()

    expect(railItem().querySelector(".animate-spin")).not.toBeNull()
    await openRecording(user)

    expect(screen.getByRole("status").textContent).toContain("この録音は会議後処理中です。終わると議事録に移ります。")
    expect(executeButton().disabled).toBe(true)
  })

  it("AC-4: 持ち主が終わった後に「更新」で取り直すと、選択を保ったまま押せるようになる", async () => {
    recordingsRef.current = [recording({ busy: true })]
    const user = userEvent.setup()
    render(tree())
    await settle()
    await openRecording(user)
    expect(executeButton().disabled).toBe(true)

    recordingsRef.current = [recording({ busy: false })]
    await user.click(screen.getByRole("button", { name: "更新" }))
    await settle()

    expect(screen.getByText(new RegExp("未議事録の記録 ·"))).toBeTruthy()
    expect(screen.getByRole("status").textContent).toContain("この録音はまだ議事録化できていません")
    expect(executeButton().disabled).toBe(false)
  })

  it("busy を確かめられなかった録音（null）は押せるまま、確かめられなかったことだけを見せる", async () => {
    recordingsRef.current = [recording({ busy: null })]
    const user = userEvent.setup()
    render(tree())
    await settle()
    await openRecording(user)

    expect(screen.getByText("処理中かどうかを確かめられませんでした。")).toBeTruthy()
    expect(executeButton().disabled).toBe(false)
  })

  it("AC-5: 「議事録化を実行」を押すと、CLI 起動より先に押した事実（session）が applog に残る", async () => {
    recordingsRef.current = [recording()]
    const user = userEvent.setup()
    render(tree())
    await settle()
    await openRecording(user)
    expect(regenerateRequests()).toHaveLength(0)

    await user.click(executeButton())

    expect(regenerateRequests()).toEqual([[{ event: "regenerate_requested", session: SESSION_TS }]])
    expect(runRegenerateMock).toHaveBeenCalledTimes(1)
    expect(recordDiagnosticMock.mock.invocationCallOrder[0]).toBeLessThan(runRegenerateMock.mock.invocationCallOrder[0])
  })

  it("AC-6: 画面の再初期化・プロジェクト切替では regenerate_requested が出ない", async () => {
    recordingsRef.current = [recording()]
    const user = userEvent.setup()
    const { rerender, unmount } = render(tree())
    await settle()
    await openRecording(user)

    for (const project of [{ name: "ProjB", path: PROJECT_B }, { name: "ProjA", path: PROJECT_A }]) {
      activeMock.current = project
      rerender(tree())
      await settle()
    }
    unmount()
    render(tree())
    await settle()

    expect(regenerateRequests()).toHaveLength(0)
  })

  it("AC-9: 作り直しジョブの実行中は録音一覧を取り直さず、終わると取り直す", async () => {
    recordingsRef.current = [recording()]
    const user = userEvent.setup()
    render(tree())
    await settle()
    await openRecording(user)
    const before = listRecordingsMock.mock.calls.length

    await user.click(executeButton())
    await settle()
    expect(listRecordingsMock.mock.calls.length).toBe(before)

    act(() => {
      emitters.onEvent?.({
        ts: "2026-10-30T12:05:00",
        level: "error",
        stage: null,
        event: "post_meeting_failed",
        payload: { error: "断られた" },
      })
    })
    await settle()
    expect(listRecordingsMock.mock.calls.length).toBeGreaterThan(before)
    expect(screen.getByText(/断られた/)).toBeTruthy()
  })
})
