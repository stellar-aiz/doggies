// @vitest-environment jsdom
// #472: 会議終了後は自動でスタンバイに戻り、左下の作業一覧から詳細を開く。
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { useListenSession } from "@/hooks/useListenSession"
import { useAgentRuns } from "@/hooks/useAgentRuns"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { ListenSessionProvider } from "@/hooks/listen-session-provider"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"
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
afterEach(async () => {
  vi.mocked((await import("@/lib/shepherd")).listRecordings).mockResolvedValue([])
})

function MeetingView() {
  const { runs, dismiss } = useAgentRuns()
  const { sessions } = useListenSession()
  const { focus } = useWorkspaceFocus()
  return (
    <>
      {runs.map(run => run.target?.kind === "meeting" && (
        <button key={run.id} onClick={() => void focus(run.projectPath, run.agent, run.target)}>
          {run.target.meetingId} {run.status}
        </button>
      ))}
      <output data-testid="sessions">{Object.keys(sessions).join(",")}</output>
      {runs.filter(run => run.status !== "running").map(run => (
        <button key={run.id} onClick={() => dismiss(run.id)}>確認済み</button>
      ))}
      <ShepherdPane />
    </>
  )
}

const tree = () => (
  <ListenSessionProvider>
    <MinutesJobProvider><PostMeetingExtrasProvider>
      <MinutesCorrectChatProvider>
        <AgentRunsProvider>
          <WorkspaceFocusProvider><PaneLayoutProvider><MeetingView /></PaneLayoutProvider></WorkspaceFocusProvider>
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
const first = () => screen.getByRole("button", { name: /listen-1/ })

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

describe("会議の終了と作業一覧（#472）", () => {
  it("保存後にエラーが届いても一覧と詳細に保存結果を残し、再実行は案内しない", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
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
    emit(0, "post_meeting_progress", { step: "transcription", done: 2, total: 4, audio_position_s: 50, audio_total_s: 100, eta_s: 71, failed: 1 })
    const rail = screen.getByRole("navigation", { name: "議事録・記録一覧" })
    expect(within(rail).getByRole("progressbar").getAttribute("value")).toBe("2")
    expect(card().textContent).toContain("50%")
    await user.click(card())
    expect(screen.getByText(/1 区間を完全に認識/)).toBeTruthy()
  })

  it("終了直後からスタンバイに戻り、停止中の詳細も一覧から開ける", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user)
    expect((startButton() as HTMLButtonElement).disabled).toBe(false)
    expect(screen.queryByText("会議の終了処理中です")).toBeNull()
    expect(card().textContent).toContain("会議を終了中")
    await user.click(card())
    expect(screen.getByText("会議を終了中")).toBeTruthy()
    expect(screen.getByRole("button", { name: "強制終了" })).toBeTruthy()
    await user.click(backButton())
    expect(startButton()).toBeTruthy()
    expect(runs[0].stop).toHaveBeenCalledTimes(1)
  })

  it.each(["成功", "失敗"])("前の議事録生成が%sしても次の聞き取りを維持する", async result => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    emit(1, "listen_started", { project_name: "ProjA", session_ts: "20261125-110000" })
    emit(1, "audio_input_status", { source: "onsite", state: "active" })
    expect(cards()).toBeNull()
    if (result === "成功") {
      emit(0, "minutes_written", { minutes_path: "/proj/a/1_Communication/Minutes/定例.md", text: "# 議事録" })
    } else {
      emit(0, "post_meeting_failed", { error: "生成失敗" })
    }
    close(0, { code: result === "成功" ? 0 : 1, signal: null })
    expect(screen.getByText("録音中")).toBeTruthy()
    expect(runs[0].stop).toHaveBeenCalledTimes(1)
    expect(runs[1].stop).not.toHaveBeenCalled()
    if (result === "失敗") {
      await user.click(first())
      expect(screen.getByText("生成失敗")).toBeTruthy()
    }
  })

  it("一覧から開いた前の会議だけを強制終了できる", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    emit(1, "listen_started", { project_name: "ProjA", session_ts: "20261125-110000" })

    await user.click(first())
    expect(screen.getByText("会議後の処理")).toBeTruthy()
    await user.click(backButton())
    expect(screen.getByRole("button", { name: "終了" })).toBeTruthy()

    await user.click(first())
    await user.click(screen.getByRole("button", { name: /listen-2/ }))
    expect(screen.getByRole("button", { name: "終了" })).toBeTruthy()
    await user.click(first())
    await user.click(screen.getByRole("button", { name: "強制終了" }))
    await user.click(screen.getByRole("button", { name: "強制終了する" }))
    expect(runs[0].kill).toHaveBeenCalledWith("force_button")
    expect(runs[1].kill).not.toHaveBeenCalled()
    expect(runs[1].stop).not.toHaveBeenCalled()

    close(0, { code: null, signal: 9 })
    await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))
    expect(screen.getByRole("button", { name: "終了" })).toBeTruthy()
    expect(cards()).toBeNull()
  })

  it("失敗行を消しても表示中の詳細は閉じず、処理終了後に共有記録を解放する", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(first())
    emit(0, "post_meeting_failed", { error: "定例の生成失敗" })
    await user.click(screen.getByRole("button", { name: "確認済み" }))
    expect(screen.getByTestId("sessions").textContent).toBe("listen-1")
    close(0, { code: 1, signal: null })
    expect(screen.getByTestId("sessions").textContent).toBe("")
    expect(screen.getByText("定例の生成失敗")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))
    expect(startButton()).toBeTruthy()
    expect(screen.queryByText("定例の生成失敗")).toBeNull()
    expect(runs[0].kill).not.toHaveBeenCalled()
  })

  // Issue #526: 失敗で処理が終わった会議はホームのカードに出さず、録音を「未議事録の記録」へ返す。
  const pendingRows = () => screen.queryAllByTitle("議事録化できていない録音（クリックで議事録化を実行）")
  const recording = (busy: boolean) =>
    ({ sessionTs: "20261125-100000", transcriptBytes: 12, preview: "冒頭", audioFile: null, minutesRel: null, busy })

  it("失敗で処理が終わるとカードが消え、録音が未議事録の記録に並ぶ", async () => {
    const user = userEvent.setup()
    const { listRecordings } = await import("@/lib/shepherd")
    vi.mocked(listRecordings).mockResolvedValue([recording(true)])
    await stopFirstMeeting(user, { post: true })
    emit(0, "post_meeting_failed", { error: "定例の生成失敗" })
    // エラーの通知後もプロセスが動いている間はカードのまま。録音はまだ並べない。
    expect(card().textContent).toContain("議事録化が完了しませんでした")
    expect(pendingRows()).toHaveLength(0)

    vi.mocked(listRecordings).mockResolvedValue([recording(false)])
    close(0, { code: 1, signal: null })
    expect(cards()).toBeNull()
    await waitFor(() => expect(pendingRows()).toHaveLength(1))
    expect(pendingRows()[0].querySelector(".animate-spin")).toBeNull()

    // 失敗の理由は作業一覧の行から読める。閉じてもカードは戻らない。
    await user.click(screen.getByRole("button", { name: "listen-1 failed" }))
    expect(screen.getByText("定例の生成失敗")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))
    expect(cards()).toBeNull()
    expect(pendingRows()).toHaveLength(1)
  })

  it("録音が残らない失敗は、ホームに何も出さず作業一覧の行だけを残す", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    emit(0, "post_meeting_failed", { error: "定例の生成失敗" })
    close(0, { code: 1, signal: null })
    expect(cards()).toBeNull()
    expect(pendingRows()).toHaveLength(0)
    expect(screen.queryByText(/未議事録の記録/)).toBeNull()
    expect(screen.getByRole("button", { name: "listen-1 failed" })).toBeTruthy()
  })

  it("開かなかった成功行を消すとその会議だけ解放し、次の聞き取りを維持する", async () => {
    const user = userEvent.setup()
    await stopFirstMeeting(user, { post: true })
    await user.click(startButton())
    await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    emit(0, "minutes_written", { minutes_path: "/proj/a/1_Communication/Minutes/定例.md", text: "# 定例" })
    close(0, { code: 0, signal: null })
    expect(screen.getByTestId("sessions").textContent).toBe("listen-1,listen-2")
    await user.click(screen.getByRole("button", { name: "確認済み" }))
    expect(screen.getByTestId("sessions").textContent).toBe("listen-2")
    expect(runs[1].stop).not.toHaveBeenCalled()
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
