// @vitest-environment jsdom
// #3616: 左下の作業一覧で議事録生成の完了行を押すと、その行の会議の議事録が開く。
// 本物の ListenSessionProvider・AgentRunsProvider・WorkspaceFocusProvider を通し、行の遷移先
// （AgentRun.target）から議事録の本文までを確かめる。プロセス（runShepherdListen）だけをモックする。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { ListenSessionProvider } from "@/hooks/listen-session-provider"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { useAgentRuns } from "@/hooks/useAgentRuns"
import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"
import type { RunShepherdListenOptions } from "@/lib/shepherd"
import type { DoggiesEnvelope } from "@/lib/doggies"

const A = "/proj/a"
const B = "/proj/b"
const MINUTES_DIR = "1_Communication/Minutes"

const { runs } = vi.hoisted(() => ({
  runs: [] as { options: RunShepherdListenOptions }[],
}))

vi.mock("@/lib/app-log", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/app-log")>()),
  appendAppLog: vi.fn(async () => {}),
  recordAppDiagnostic: vi.fn(),
}))
vi.mock("@/lib/user-settings", () => ({
  getTranscriptionInUse: vi.fn(async () => []),
  getDelayedTranscription: vi.fn(async () => ({ minutes: 0, maxMinutes: 60 })),
}))
// 実アプリと同じく、表示中のプロジェクトは WorkspaceFocusProvider の選択から決まる。
vi.mock("@/components/layout", async () => {
  const { useWorkspaceFocus } = await import("@/hooks/useWorkspaceFocus")
  const names: Record<string, string> = { "/proj/a": "ProjA", "/proj/b": "ProjB" }
  return {
    useActiveProject: () => {
      const { projectPath } = useWorkspaceFocus()
      return projectPath ? { name: names[projectPath], path: projectPath } : null
    },
    useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
  }
})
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
    runs.push({ options })
    return { stop: vi.fn(), kill: vi.fn(), chat: vi.fn(async () => {}) }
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
  const minutes = [{ name: "20261101_旧い定例.md", relPath: "1_Communication/Minutes/20261101_旧い定例.md" }]
  return withEditRead({
    listMinutes: vi.fn(async () => minutes),
    // 左の一覧（#3636）は Minutes 直下だけを読む。
    listMinutesDir: vi.fn(async (_dir: string, rel: string) => ({ folders: [], minutes: rel === "1_Communication/Minutes" ? minutes : [] })),
    // 本文はパスごとに異なるので、表示された本文で対象の会議を照合できる。
    readProjectFile: vi.fn(async (_dir: string, relPath: string) => `本文: ${relPath}`),
    writeProjectFile: vi.fn(async () => {}),
  })
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  runs.length = 0
  vi.clearAllMocks()
})

/** 左下の作業一覧の代役。議事録生成の行を押すと、一覧と同じく run の遷移先へ focus する。 */
function WorkRail() {
  const { runs: agentRuns } = useAgentRuns()
  const { focus, selectProject } = useWorkspaceFocus()
  return (
    <div>
      <button onClick={() => selectProject(A)}>Aを表示</button>
      <button onClick={() => selectProject(B)}>Bを表示</button>
      {agentRuns.filter((run) => run.activity === "generating-minutes").map((run) => (
        <button
          key={run.id}
          data-status={run.status}
          onClick={() => void focus(run.projectPath, run.agent, run.target)}
        >
          {`作業行 ${run.target?.kind === "meeting" ? run.target.meetingId : "遷移先なし"}`}
        </button>
      ))}
    </div>
  )
}

const tree = () => (
  <WorkspaceFocusProvider>
    <ListenSessionProvider>
      <MinutesJobProvider><PostMeetingExtrasProvider>
        <MinutesCorrectChatProvider>
          <AgentRunsProvider>
            <WorkRail />
            <PaneLayoutProvider><ShepherdPane /></PaneLayoutProvider>
          </AgentRunsProvider>
        </MinutesCorrectChatProvider>
      </PostMeetingExtrasProvider></MinutesJobProvider>
    </ListenSessionProvider>
  </WorkspaceFocusProvider>
)

const emit = (index: number, event: string, payload: object) =>
  act(() => runs[index].options.onEvent({ event, payload, ts: "now", level: "info", stage: null } as DoggiesEnvelope))
const close = (index: number) => act(() => runs[index].options.onClose?.({ code: 0, signal: null }))

const minutesRel = (title: string) => `${MINUTES_DIR}/${title}.md`
const body = (title: string) => `本文: ${minutesRel(title)}`
// 議事録のダイアログ（モーダル）が開いている間も、通知のクリックは同じ遷移を通る（#2605）ので hidden も拾う。
const row = (meetingId: string) => screen.getByRole("button", { name: `作業行 ${meetingId}`, hidden: true })

/** A で会議を 1 本聴き、議事録の生成まで終える。 */
async function meeting(user: ReturnType<typeof userEvent.setup>, sessionTs: string, title: string) {
  const index = runs.length
  await user.click(screen.getByRole("button", { name: /この場の会議を聴く/ }))
  await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
  emit(index, "listen_started", { project_name: "ProjA", session_ts: sessionTs })
  emit(index, "audio_input_status", { source: "onsite", state: "active" })
  await user.click(screen.getByRole("button", { name: "終了" }))
  emit(index, "post_meeting_started", { steps: ["minutes"], session_ts: sessionTs })
  // 生成中の行は、その会議を遷移先に持つ。
  expect(row(`listen-${index + 1}`).getAttribute("data-status")).toBe("running")
  expect(screen.getByRole("button", { name: /この場の会議を聴く/ })).toBeTruthy()
  emit(index, "minutes_written", { minutes_path: `${A}/${minutesRel(title)}`, text: `# ${title}` })
  close(index)
  expect(row(`listen-${index + 1}`).getAttribute("data-status")).toBe("finished")
}

describe("議事録生成の完了行から、その会議の議事録を開く（#3616）", () => {
  it("AC-1: 同じプロジェクトで別の会議を表示していても、押した行の会議の議事録が開く", async () => {
    const user = userEvent.setup()
    render(tree())
    await user.click(screen.getByRole("button", { name: "Aを表示" }))
    await meeting(user, "20261130-090000", "20261130_0900_定例")
    await meeting(user, "20261130-100000", "20261130_1000_顧客")
    await user.click(row("listen-2"))
    expect(await screen.findByText(body("20261130_1000_顧客"))).toBeTruthy()

    fireEvent.click(row("listen-1"))

    expect(await screen.findByText(body("20261130_0900_定例"))).toBeTruthy()
    expect(screen.getByRole("dialog").textContent).toContain("20261130_0900_定例.md")
    expect(screen.queryByText(body("20261130_1000_顧客"))).toBeNull()

    // もう一方の行を押せば、その行の会議の議事録に切り替わる。
    fireEvent.click(row("listen-2"))
    expect(await screen.findByText(body("20261130_1000_顧客"))).toBeTruthy()
    expect(screen.queryByText(body("20261130_0900_定例"))).toBeNull()
  })

  it("AC-1: 別の議事録のダイアログを開いていても、押した行の会議の議事録に置き換わる", async () => {
    const user = userEvent.setup()
    render(tree())
    await user.click(screen.getByRole("button", { name: "Aを表示" }))
    await meeting(user, "20261130-090000", "20261130_0900_定例")
    // スタンバイの議事録レールから別の議事録を開いている。
    await user.click(await screen.findByRole("button", { name: /20261101_旧い定例/ }))
    expect(await screen.findByText(`本文: ${MINUTES_DIR}/20261101_旧い定例.md`)).toBeTruthy()

    fireEvent.click(row("listen-1"))

    expect(await screen.findByText(body("20261130_0900_定例"))).toBeTruthy()
    await waitFor(() => expect(screen.queryByText(`本文: ${MINUTES_DIR}/20261101_旧い定例.md`)).toBeNull())
  })

  it("AC-2: B を表示していても、A の完了行を押すと A のシェパードでその会議の議事録が開く", async () => {
    const user = userEvent.setup()
    render(tree())
    await user.click(screen.getByRole("button", { name: "Aを表示" }))
    await meeting(user, "20261130-090000", "20261130_0900_定例")
    await meeting(user, "20261130-100000", "20261130_1000_顧客")
    await user.click(screen.getByRole("button", { name: "Bを表示" }))
    expect(screen.queryByText(body("20261130_1000_顧客"))).toBeNull()

    await user.click(row("listen-1"))

    expect(await screen.findByText(body("20261130_0900_定例"))).toBeTruthy()
    expect(screen.queryByText(body("20261130_1000_顧客"))).toBeNull()
  })

  it("会議を「スタンバイに戻る」で片付けた後も、完了行が保持する議事録を開く", async () => {
    const user = userEvent.setup()
    render(tree())
    await user.click(screen.getByRole("button", { name: "Aを表示" }))
    await meeting(user, "20261130-090000", "20261130_0900_定例")
    await user.click(row("listen-1"))
    await screen.findByRole("dialog")
    await user.keyboard("{Escape}")
    await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))
    await user.click(screen.getByRole("button", { name: "Bを表示" }))

    await user.click(row("listen-1"))

    expect(await screen.findByText(body("20261130_0900_定例"))).toBeTruthy()
  })
  it("生成時の会話キーから改名後の議事録を開く", async () => {
    const user = userEvent.setup()
    const original = minutesRel("original")
    localStorage.setItem("doggies:shepherd-correct:sessions-v1", JSON.stringify({
      [`${A}::${original}`]: { sessionId: "correct-1", minutesRelPath: minutesRel("renamed") },
    }))
    render(tree())
    await user.click(screen.getByRole("button", { name: "Aを表示" }))
    await meeting(user, "20261130-090000", "original")
    await user.click(row("listen-1"))
    expect(await screen.findByText(body("renamed"))).toBeTruthy()
  })
})

it("失敗の詳細を閉じても同じ作業行から再表示できる（#471）", async () => {
  const user = userEvent.setup()
  render(tree())
  await user.click(screen.getByRole("button", { name: "Aを表示" }))
  await user.click(screen.getByRole("button", { name: /この場の会議を聴く/ }))
  await user.click(screen.getByRole("button", { name: "聞き取りを開始" }))
  emit(0, "listen_started", { project_name: "ProjA", session_ts: "20261130-090000" })
  await user.click(screen.getByRole("button", { name: "終了" }))
  emit(0, "post_meeting_started", { steps: ["minutes"] })
  emit(0, "post_meeting_failed", { error: "定例の議事録生成に失敗" })
  close(0)
  expect(row("listen-1").getAttribute("data-status")).toBe("failed")
  await user.click(row("listen-1"))
  expect(screen.getByText("定例の議事録生成に失敗")).toBeTruthy()
  await user.click(screen.getByRole("button", { name: "スタンバイに戻る" }))
  expect(screen.queryByText("定例の議事録生成に失敗")).toBeNull()
  await user.click(screen.getByRole("button", { name: "Bを表示" }))
  await user.click(row("listen-1"))
  expect(await screen.findByText("定例の議事録生成に失敗")).toBeTruthy()
})
