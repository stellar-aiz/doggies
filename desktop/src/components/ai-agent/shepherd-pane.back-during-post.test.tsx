// @vitest-environment jsdom
// #3474: 会議の終了処理中に「戻る」で聴取を始める画面へ戻り、同じプロジェクトで次の会議を始められる。
// 前の会議の後処理は止めずに札へ回し、札から開き直して進み具合・強制終了・議事録を使える。
// 既存の shepherd-pane の試験は useListenSession を「1 プロジェクト 1 セッション」でモックしているので、
// ここでは本物の ListenSessionProvider を使い、プロセス（runShepherdListen）だけをモックする。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { ListenSessionProvider } from "@/hooks/listen-session-provider"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"
import { recordAppDiagnostic } from "@/lib/app-log"
import type { DoggiesEnvelope } from "@/lib/doggies"
import type { RunShepherdListenOptions } from "@/lib/shepherd"

const { project, runs } = vi.hoisted(() => ({
  project: { current: { name: "ProjA", path: "/proj/a" } },
  runs: [] as { options: RunShepherdListenOptions; stop: ReturnType<typeof vi.fn>; kill: ReturnType<typeof vi.fn> }[],
}))

vi.mock("@/lib/app-log", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/app-log")>()),
  recordAppDiagnostic: vi.fn(),
}))
vi.mock("@/lib/user-settings", () => ({
  getTranscriptionInUse: vi.fn(async () => []),
  getDelayedTranscription: vi.fn(async () => ({ minutes: 0, maxMinutes: 60 })),
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => project.current,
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
vi.mock("@/hooks/useDobermanChat", () => ({ useDobermanChat: () => ({ jobs: {} }) }))
// ListenSessionProvider が読む ProjectsContext は本物を使う（Provider が無ければ録音を見つけ直さない。Issue #306）。
vi.mock("@/hooks/useProjects", async (importOriginal) => ({
  ProjectsContext: (await importOriginal<typeof import("@/hooks/useProjects")>()).ProjectsContext,
  useProjects: () => ({ projects: [{ name: "ProjA", path: "/proj/a" }, { name: "ProjB", path: "/proj/b" }] }),
}))
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
vi.mock("@/lib/shepherd", () => ({
  runShepherdListen: (options: RunShepherdListenOptions) => {
    const run = { stop: vi.fn(), kill: vi.fn(), chat: vi.fn(async () => {}) }
    runs.push({ options, stop: run.stop, kill: run.kill })
    return run
  },
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
  listPostMeetingExtras: vi.fn(async () => []),
  runPostMeetingExtras: vi.fn(),
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    listMinutesDir: vi.fn(async () => ({ folders: [], minutes: [] })),
    readProjectFile: vi.fn(async () => ""),
    writeProjectFile: vi.fn(async () => {}),
  })
})

afterEach(() => {
  cleanup()
  runs.length = 0
  project.current = { name: "ProjA", path: "/proj/a" }
  vi.clearAllMocks()
})

const tree = () => (
  <ListenSessionProvider>
    <MinutesJobProvider><PostMeetingExtrasProvider>
      <MinutesCorrectChatProvider>
        <AgentRunsProvider>
          <PaneLayoutProvider><ShepherdPane /></PaneLayoutProvider>
        </AgentRunsProvider>
      </MinutesCorrectChatProvider>
    </PostMeetingExtrasProvider></MinutesJobProvider>
  </ListenSessionProvider>
)

const emit = (index: number, event: string, payload: object) =>
  act(() => runs[index].options.onEvent({ event, payload, ts: "now", level: "info", stage: null } as DoggiesEnvelope))
const close = (index: number, result: { code: number | null; signal: number | null }) =>
  act(() => runs[index].options.onClose?.(result))

const startButton = () => screen.getByRole("button", { name: /この場の会議を聴く/ })
const backButton = () => screen.getByRole("button", { name: "戻る" })
const cards = () => screen.queryByRole("list", { name: "前の会議" })
const card = () => within(cards()!).getByRole("button")

/** 1 本目を始めて「終了」まで進める。post=true なら後処理の画面まで進める。 */
async function stopFirstMeeting(user: ReturnType<typeof userEvent.setup>, { post = false } = {}) {
  const view = render(tree())
  await user.click(startButton())
  await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
  emit(0, "listen_started", { project_name: "ProjA", session_ts: "20261125-100000" })
  emit(0, "audio_input_status", { source: "onsite", state: "active" })
  await user.click(screen.getByRole("button", { name: "終了" }))
  expect(runs[0].stop).toHaveBeenCalledWith("end_button")
  if (post) {
    emit(0, "post_meeting_started", { steps: ["minutes"], session_ts: "20261125-100000" })
    emit(0, "post_meeting_progress", { step: "transcription" })
  }
  return view
}

describe("終了処理中の「戻る」（#3474）", () => {
  it("保存後にエラーが届いても一覧と詳細に保存結果を残し、再実行は案内しない", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(backButton())
    emit(0, "post_meeting_progress", { step: "transcription", done: 3, total: 3, failed: 1 })
    emit(0, "minutes_written", { minutes_path: "/proj/a/1_Communication/Minutes/m.md", text: "# 議事録" })
    emit(0, "error", { message: "保存後の処理でエラー" })
    const label = "議事録を保存しました（一部未認識）"
    expect(card().textContent).toContain(label)
    await user.click(card())
    expect(screen.getByText(label)).toBeTruthy()
    expect(screen.getByText("保存後の処理でエラー")).toBeTruthy()
    expect(screen.queryByText(/議事録化を再実行/)).toBeNull()
  })

  it("保存済みファイルが一覧に現れたら進捗行と入れ替える", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(backButton())
    const { listMinutesDir } = await import("@/lib/project-files")
    const name = "20261125_1000_定例.md"
    const relPath = "1_Communication/Minutes/" + name
    vi.mocked(listMinutesDir).mockResolvedValueOnce({ folders: [], minutes: [{ name, relPath }] })
    emit(0, "minutes_written", { minutes_path: "/proj/a/" + relPath, text: "# 議事録" })
    expect(await screen.findByTitle(name)).toBeTruthy()
    expect(cards()).toBeNull()
  })

  it("議事録一覧の進捗から詳細を開くと未認識区間がわかる", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(backButton())
    emit(0, "post_meeting_progress", { step: "transcription", done: 2, total: 4, audio_position_s: 50, audio_total_s: 100, eta_s: 71, failed: 1 })
    const rail = screen.getByRole("navigation", { name: "議事録・記録一覧" })
    expect(within(rail).getByRole("progressbar").getAttribute("value")).toBe("2")
    expect(card().textContent).toContain("50%")
    await user.click(card())
    expect(screen.getByText(/1 区間を完全に認識/)).toBeTruthy()
  })

  it("AC-1・AC-2・AC-11: 「終了」直後の画面で戻ると、聴取を始める画面に戻り、札が出て、記録が 1 行残る", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user)
    expect(screen.getByRole("heading", { name: "会議の終了処理中です" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "強制終了" })).toBeTruthy()

    await user.click(backButton())

    expect((startButton() as HTMLButtonElement).disabled).toBe(false)
    expect(card().textContent).toContain("11/25 10:00")
    expect(card().getAttribute("data-meeting-state")).toBe("processing")
    expect(runs[0].kill).not.toHaveBeenCalled()
    const backs = vi.mocked(recordAppDiagnostic).mock.calls.filter(([f]) => f.event === "listen_back")
    expect(backs).toEqual([[{ event: "listen_back", session: "20261125-100000", reason: "back_while_stopping" }]])
  })

  it("AC-1・AC-11: 後処理の画面でも戻れて、押した画面が記録に残る", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    expect(screen.getByText("会議後の処理")).toBeTruthy()
    expect(screen.getByRole("button", { name: "強制終了" })).toBeTruthy()

    await user.click(backButton())

    expect(startButton()).toBeTruthy()
    expect(card().textContent).toContain("文字起こし中")
    expect(vi.mocked(recordAppDiagnostic)).toHaveBeenCalledWith({ event: "listen_back", session: "20261125-100000", reason: "back_while_post" })
  })

  it("AC-3・AC-4: 戻った先で次の聴取を始められ、前の会議が終わると札が完了に変わり、聴取は止まらない", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(backButton())
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))

    expect(runs).toHaveLength(2)
    expect(runs[1].options.projectDir).toBe("/proj/a")
    emit(1, "listen_started", { project_name: "ProjA", session_ts: "20261125-110000" })
    emit(1, "audio_input_status", { source: "onsite", state: "active" })
    expect(screen.getByText("録音中")).toBeTruthy()
    expect(card().getAttribute("data-meeting-state")).toBe("processing")

    emit(0, "minutes_written", { minutes_path: "/proj/a/1_Communication/Minutes/20261125_1000_定例.md", text: "# 議事録" })
    close(0, { code: 0, signal: null })

    expect(card().getAttribute("data-meeting-state")).toBe("done")
    expect(card().textContent).toContain("議事録ができました")
    expect(screen.getByText("録音中")).toBeTruthy()
    expect(screen.getByRole("button", { name: "終了" })).toBeTruthy()
    expect(runs[1].stop).not.toHaveBeenCalled()
  })

  it("AC-5・AC-6: 札から後処理の画面を開き直して戻れ、強制終了は前の会議だけを止める", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(backButton())
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    emit(1, "listen_started", { project_name: "ProjA", session_ts: "20261125-110000" })

    // 会議中の画面にも札が出ていて、そこから開き直せる。
    await user.click(card())
    expect(screen.getByText("会議後の処理")).toBeTruthy()
    await user.click(backButton())
    expect(screen.getByRole("button", { name: "終了" })).toBeTruthy()

    await user.click(card())
    await user.click(screen.getByRole("button", { name: "強制終了" }))
    await user.click(screen.getByRole("button", { name: "強制終了する" }))
    expect(runs[0].kill).toHaveBeenCalledWith("force_button")
    expect(runs[1].kill).not.toHaveBeenCalled()
    expect(runs[1].stop).not.toHaveBeenCalled()

    close(0, { code: null, signal: 9 })
    await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))
    expect(screen.getByRole("button", { name: "終了" })).toBeTruthy()
    expect(card().getAttribute("data-meeting-state")).toBe("failed")
  })

  it("札は、処理が終わったあと開き直して「スタンバイに戻る」で片付く", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(backButton())
    emit(0, "minutes_written", { minutes_path: "/proj/a/1_Communication/Minutes/20261125_1000_定例.md", text: "# 議事録" })
    close(0, { code: 0, signal: null })
    expect(card().getAttribute("data-meeting-state")).toBe("done")

    await user.click(card())
    await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))

    expect(startButton()).toBeTruthy()
    expect(cards()).toBeNull()
  })

  it("AC-7: 前の会議が処理中のまま 2 本目も終了すると、両方の札が別々に進む", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(backButton())
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    emit(1, "listen_started", { project_name: "ProjA", session_ts: "20261125-110000" })
    await user.click(screen.getByRole("button", { name: "終了" }))
    emit(1, "post_meeting_started", { steps: ["minutes"], session_ts: "20261125-110000" })
    // 2 本目は戻っていないので、その後処理の画面が出て、1 本目は札のまま。
    expect(screen.getByText("会議後の処理")).toBeTruthy()
    await user.click(backButton())

    const list = within(cards()!).getAllByRole("button")
    expect(list.map((b) => b.getAttribute("data-meeting-state"))).toEqual(["processing", "processing"])
    emit(1, "minutes_written", { minutes_path: "/m2.md", text: "2" })
    expect(within(cards()!).getAllByRole("button").map((b) => b.getAttribute("data-meeting-state"))).toEqual(["processing", "done"])
    emit(0, "minutes_written", { minutes_path: "/m1.md", text: "1" })
    expect(within(cards()!).getAllByRole("button").map((b) => b.getAttribute("data-meeting-state"))).toEqual(["done", "done"])
  })

  it("AC-8: 戻らずに待てば、従来どおり処理が終わると「スタンバイに戻る」になる", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    emit(0, "minutes_written", { minutes_path: "/m1.md", text: "1" })
    close(0, { code: 0, signal: null })
    expect(screen.queryByRole("button", { name: "戻る" })).toBeNull()
    await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))
    expect(startButton()).toBeTruthy()
    expect(cards()).toBeNull()
  })

  it("AC-9: 別のプロジェクトで聞き取り中なら、従来どおり確認を挟む", async () => {
    const user = userEvent.setup()
    const view = render(tree())
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    emit(0, "listen_started", { project_name: "ProjA", session_ts: "20261125-100000" })

    project.current = { name: "ProjB", path: "/proj/b" }
    view.rerender(tree())
    await user.click(startButton())
    expect(screen.getByText("/proj/b")).toBeTruthy()
    expect(screen.getByText(/「ProjA」の聞き取りを終了/)).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "キャンセル" }))
    expect(runs[0].stop).not.toHaveBeenCalled()
    expect(runs).toHaveLength(1)
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "終了してこのプロジェクトで開始" }))
    expect(runs[0].stop).toHaveBeenCalledWith("stop_and_start")
    expect(runs).toHaveLength(2)
    expect(runs[1].options.projectDir).toBe("/proj/b")
  })

  it("確認中にプロジェクトが変わると開始要求を取り消す", async () => {
    const user = userEvent.setup()
    const view = render(tree())
    await user.click(startButton())
    expect(screen.getByText("/proj/a")).toBeTruthy()
    project.current = { name: "ProjB", path: "/proj/b" }
    view.rerender(tree())
    expect(screen.queryByRole("alertdialog")).toBeNull()
    expect(runs).toHaveLength(0)
  })
})
