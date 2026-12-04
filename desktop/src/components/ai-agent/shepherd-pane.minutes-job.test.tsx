import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { primaryLabel } from "@/components/agent-run-label"
// @vitest-environment jsdom
// #1655 回帰テスト。議事録化（外部記録の取り込み #1294 / 再議事録化 #1105）の寿命が
// MinutesJobProvider に移り、**プロジェクト切替でプロセスが殺されない**ことを検証する。
//
// バグは ShepherdPane が `useEffect(..., [projectPath])` の cleanup から `cancel()` を
// 呼んでいた点で、左サイドバーで別プロジェクトを選ぶだけで議事録化が SIGKILL され、
// しかも Agent 一覧には「終了」と表示されて成功と区別が付かなかった。
//
// プロジェクト切替は useActiveProject の返す値を差し替えて再描画することで再現する
// （合成入力は WKWebView へ届かないため、遷移は state レベルで表現する）。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { DoggiesEnvelope } from "@/lib/doggies"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { useAgentRuns } from "@/hooks/useAgentRuns"
import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"

const PROJECT_A = "/proj/a"
const PROJECT_B = "/proj/b"
const TRANSCRIPT = `${PROJECT_A}/2_Data/transcript.txt`
const SESSION_TS = "20260801-100000"

// 左サイドバーの選択（= useActiveProject）。テストが差し替えて再描画するとプロジェクト切替になる。
const { activeMock, selectionMock, clearSelection } = vi.hoisted(() => ({
  activeMock: { current: { name: "ProjA", path: "/proj/a" } },
  selectionMock: { current: ["/proj/a/2_Data/transcript.txt"] as string[] },
  clearSelection: vi.fn(),
}))

vi.mock("@/components/layout", () => ({
  useActiveProject: () => activeMock.current,
  useSelectedPaths: () => ({
    paths: selectionMock.current,
    toggle: vi.fn(),
    clear: clearSelection,
    openTree: vi.fn(),
  }),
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

// 会議セッション（listen）と ToDo 取込みは本テストの関心外。空で固定する。
vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({ sessions: {}, liveSession: null, start: vi.fn(), stop: vi.fn(), kill: vi.fn(), clear: vi.fn() }),
}))
// 文脈のメンテ（#1872）も AgentRunsProvider の導出元。ここでは走っていない状態で固定する。
vi.mock("@/hooks/useDobermanChat", () => ({
  useDobermanChat: () => ({ jobs: {} }),
}))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({
    projects: [
      { name: "ProjA", path: "/proj/a" },
      { name: "ProjB", path: "/proj/b" },
    ],
  }),
}))
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))

// 議事録化の 2 経路の CLI 呼び出しを差し替え、onEvent をテストから任意のタイミングで撃つ。
// cancel は「殺されたか」の観測点そのものなので、呼び出し回数を数える。
const { runIngestMock, runRegenerateMock, listRecordingsMock, cancelIngest, cancelRegenerate, emitters } = vi.hoisted(
  () => {
    const emitters: { onEvent?: (e: DoggiesEnvelope) => void } = {}
    const cancelIngest = vi.fn()
    const cancelRegenerate = vi.fn()
    return {
      emitters,
      cancelIngest,
      cancelRegenerate,
      runIngestMock: vi.fn((options: { onEvent: (e: DoggiesEnvelope) => void }) => {
        emitters.onEvent = options.onEvent
        return { cancel: cancelIngest }
      }),
      runRegenerateMock: vi.fn((options: { onEvent: (e: DoggiesEnvelope) => void }) => {
        emitters.onEvent = options.onEvent
        return { cancel: cancelRegenerate }
      }),
      listRecordingsMock: vi.fn(async () => [
        { sessionTs: "20260801-100000", minutesRel: null, transcriptBytes: 12, preview: "録音の冒頭", audioFile: null },
      ]),
    }
  }
)

vi.mock("@/lib/shepherd", () => ({
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: runRegenerateMock,
  runIngest: runIngestMock,
  listRecordings: listRecordingsMock,
  // 開始前カードの言語トグルの既定（#1732）。lib の実定数と同値。
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))

// 議事録の本文はディスクが正（本文の所有者は useProjectFile。#1918 / #1919）。ジョブが
// 書いたファイルを読ませるため、生成対象のパスに本文を持たせた代役ディスクを置く。
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  const minutes = [{ name: "20260801_alpha.md", relPath: "1_Communication/Minutes/20260801_alpha.md" }]
  return withEditRead({
    listMinutes: vi.fn(async () => minutes),
    // 左の一覧（#3636）は Minutes 直下だけを読む。
    listMinutesDir: vi.fn(async (_dir: string, rel: string) => ({ folders: [], minutes: rel === "1_Communication/Minutes" ? minutes : [] })),
    readProjectFile: vi.fn(async (_dir: string, relPath: string) =>
      relPath === "1_Communication/Minutes/20260801_alpha.md" ? "生成された議事録本文" : ""
    ),
    writeProjectFile: vi.fn(async () => {}),
  })
})

/** 左ペイン Agent 一覧の代役（`id|補助表記|状態` を 1 行 1 run で書き出す）。 */
function Observer() {
  const { runs } = useAgentRuns()
  return (
    <ul data-testid="runs">
      {runs.map((r) => (
        <li key={r.id}>{`${r.id}|${primaryLabel(r)}|${r.status}`}</li>
      ))}
    </ul>
  )
}

const observed = () => [...screen.getByTestId("runs").children].map((li) => li.textContent)
const runningRuns = () => observed().filter((row) => row?.endsWith("|running"))

// 要素は毎回作り直す。同一の element を rerender へ渡すと React が再描画を省略し、
// プロジェクト切替が起きていないのにテストが通ってしまう。
const tree = () => (
  <MinutesJobProvider><PostMeetingExtrasProvider>
  <MinutesCorrectChatProvider>
    <AgentRunsProvider>
      <ShepherdPane />
      <Observer />
    </AgentRunsProvider>
  </MinutesCorrectChatProvider>
  </PostMeetingExtrasProvider></MinutesJobProvider>
)

/** standby の非同期な一覧取得（listMinutes / listRecordings）を flush する。 */
const settle = () => act(async () => await Promise.resolve())

afterEach(() => {
  cleanup()
  emitters.onEvent = undefined
  activeMock.current = { name: "ProjA", path: PROJECT_A }
  selectionMock.current = [TRANSCRIPT]
  vi.clearAllMocks()
})

/** 外部記録の議事録化を開始する。 */
async function startImport(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "外部の記録から議事録を作成" }))
  await user.click(screen.getByRole("button", { name: "議事録化を実行" }))
}

/** 未議事録の記録から再議事録化を開始する。 */
async function startRegenerate(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: new RegExp(`${SESSION_TS}|08/01 10:00`) }))
  await user.click(screen.getByRole("button", { name: "議事録化を実行" }))
}

/** 左サイドバーで別プロジェクトを選ぶ（= projectPath が変わる）。 */
async function switchTo(project: { name: string; path: string }, rerender: (ui: React.ReactNode) => void) {
  activeMock.current = project
  // 切替先では前プロジェクトの 📎 選択は持ち越されない（Layout の実挙動）。
  selectionMock.current = []
  rerender(tree())
  await settle()
}

describe("議事録化の寿命は provider が持つ（#1655）", () => {
  it("AC-1: 外部記録の議事録化中にプロジェクトを切り替えても cancel されない", async () => {
    const user = userEvent.setup()
    const { rerender } = render(tree())
    await settle()

    await startImport(user)
    expect(runIngestMock).toHaveBeenCalledTimes(1)

    await switchTo({ name: "ProjB", path: PROJECT_B }, rerender)

    expect(cancelIngest).not.toHaveBeenCalled()
  })

  it("AC-2: 再議事録化中にプロジェクトを切り替えても cancel されない", async () => {
    const user = userEvent.setup()
    const { rerender } = render(tree())
    await settle()

    await startRegenerate(user)
    expect(runRegenerateMock).toHaveBeenCalledTimes(1)

    await switchTo({ name: "ProjB", path: PROJECT_B }, rerender)

    expect(cancelRegenerate).not.toHaveBeenCalled()
  })

  it("AC-3: 切替後も起動元プロジェクトの run が稼働中として Agent 一覧に残る", async () => {
    const user = userEvent.setup()
    const { rerender } = render(tree())
    await settle()

    await startImport(user)
    expect(runningRuns()).toEqual([`${PROJECT_A}::meeting::import|外部の記録を議事録化中|running`])

    await switchTo({ name: "ProjB", path: PROJECT_B }, rerender)

    // 切替先の画面を見ていても、起動元プロジェクトの稼働として残り続ける（終了へ落ちない）。
    expect(runningRuns()).toEqual([`${PROJECT_A}::meeting::import|外部の記録を議事録化中|running`])
  })

  it("AC-4: 切替中に生成が完了し、戻ると議事録が中央に出て稼働から外れる", async () => {
    const user = userEvent.setup()
    const { rerender } = render(tree())
    await settle()

    await startImport(user)
    await switchTo({ name: "ProjB", path: PROJECT_B }, rerender)

    await act(async () => {
      emitters.onEvent?.({
        event: "minutes_written",
        ts: "2026-08-01T09:03:00Z",
        level: "info",
        stage: null,
        payload: { minutes_path: "1_Communication/Minutes/20260801_alpha.md", text: "生成された議事録本文" },
      } as DoggiesEnvelope)
    })

    // 別プロジェクトを見ている間は、その議事録は中央に出ない。
    expect(screen.queryByText("生成された議事録本文")).toBeNull()
    expect(runningRuns()).toEqual([])

    await switchTo({ name: "ProjA", path: PROJECT_A }, rerender)

    expect(await screen.findByRole("heading", { name: /情報収集AI.*シェパード/ })).toBeTruthy()
    expect(screen.queryByRole("dialog")).toBeNull()
    await user.click(screen.getByRole("button", { name: "20260801_alpha.md" }))
    expect(await screen.findByText("生成された議事録本文")).toBeTruthy()
  })

  it("AC-5: 切替後に戻ると取り込みビューが開いた状態で進捗が復元される", async () => {
    const user = userEvent.setup()
    const { rerender } = render(tree())
    await settle()

    await startImport(user)
    await switchTo({ name: "ProjB", path: PROJECT_B }, rerender)
    // 切替先では前プロジェクトの進捗は出ない（ジョブは projectDir 単位）。
    expect(screen.queryByText(/議事録を生成しています…/)).toBeNull()

    await switchTo({ name: "ProjA", path: PROJECT_A }, rerender)

    expect(await screen.findByText(/議事録を生成しています…/)).toBeTruthy()
    expect(screen.getByRole("button", { name: "停止" })).toBeTruthy()
  })

  it("AC-6: 停止ボタンを押したときだけ cancel され、稼働から外れる", async () => {
    const user = userEvent.setup()
    render(tree())
    await settle()

    await startImport(user)
    expect(runningRuns()).toHaveLength(1)

    await user.click(screen.getByRole("button", { name: "停止" }))

    expect(cancelIngest).toHaveBeenCalledTimes(1)
    expect(runningRuns()).toEqual([])
  })

  it("AC-7: 実行中に同じプロジェクトでもう一度実行しても二重起動しない", async () => {
    const user = userEvent.setup()
    render(tree())
    await settle()

    await startImport(user)
    expect(runIngestMock).toHaveBeenCalledTimes(1)

    // 走行中は取り込みビューが進捗表示に畳まれるので、未議事録の記録から開始を試みる。
    // ボタンは非活性で、押しても新しいプロセスは生えない。
    await user.click(screen.getByRole("button", { name: new RegExp(`${SESSION_TS}|08/01 10:00`) }))
    const execute = screen.getByRole("button", { name: "議事録化を実行" })
    expect(execute.hasAttribute("disabled")).toBe(true)
    await user.click(execute)

    expect(runIngestMock).toHaveBeenCalledTimes(1)
    expect(runRegenerateMock).not.toHaveBeenCalled()
  })
})

const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>
