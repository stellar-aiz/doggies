// @vitest-environment jsdom
// チャットから議事録を作る操作（#164）。実 ShepherdPane と実 provider を描画し、CLI の行だけをテストから流す。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { useAgentRuns } from "@/hooks/useAgentRuns"
import { applyLanguage } from "@/lib/i18n"

type Handlers = {
  onEvent: (e: unknown) => void
  onClose: (r: { code: number | null; signal: number | null }) => void
  onError: (e: unknown) => void
}

const mock = vi.hoisted(() => ({
  project: { name: "ProjA", path: "/proj/a" },
  runs: [] as unknown[],
  cancel: vi.fn(),
  ingest: vi.fn(() => ({ cancel: vi.fn() })),
  connectors: vi.fn(),
  diagnostic: vi.fn(),
  selection: [] as string[],
}))
const handlers = () => mock.runs.at(-1) as Handlers

vi.mock("@/components/layout", () => ({
  useActiveProject: () => mock.project,
  useSelectedPaths: () => ({ paths: mock.selection, toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))
vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({
    states: { shepherd: { phase: "completed", assets: {} }, husky: { phase: "completed", assets: {} } },
    consentGiven: true,
    giveConsent: vi.fn(),
  }),
}))
vi.mock("@/components/markdown-text", () => ({ MarkdownText: ({ children }: { children?: string }) => <div>{children}</div> }))
vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({ sessions: {}, liveSession: null, start: vi.fn(), stop: vi.fn(), kill: vi.fn(), clear: vi.fn() }),
}))
vi.mock("@/hooks/useDobermanChat", () => ({ useDobermanChat: () => ({ jobs: {} }) }))
vi.mock("@/hooks/useProjects", () => ({ useProjects: () => ({ projects: [] }) }))
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
vi.mock("@/lib/app-log", async (original) => ({
  ...(await original<typeof import("@/lib/app-log")>()),
  appendAppLog: vi.fn(async () => {}),
  recordAppDiagnostic: mock.diagnostic,
}))
vi.mock("@/lib/connectors", async (original) => ({
  ...(await original<typeof import("@/lib/connectors")>()),
  listConnectors: mock.connectors,
}))
vi.mock("@/lib/shepherd", () => ({
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: mock.ingest,
  runChatMinutes: (options: unknown) => {
    mock.runs.push(options)
    return { cancel: mock.cancel }
  },
  listRecordings: vi.fn(async () => []),
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    listMinutes: vi.fn(async () => []),
    listMinutesDir: vi.fn(async () => ({ folders: [], minutes: [] })),
    readProjectFile: vi.fn(async (_dir: string, rel: string) => `本文 ${rel}`),
    writeProjectFile: vi.fn(async () => {}),
  })
})

function Runs() {
  const { runs } = useAgentRuns()
  return <ul data-testid="runs">{runs.map((r) => <li key={r.id}>{`${r.id}|${r.activity}|${r.status}`}</li>)}</ul>
}
const tree = () => (
  <PaneLayoutProvider><MinutesJobProvider><PostMeetingExtrasProvider><MinutesCorrectChatProvider>
    <AgentRunsProvider><ShepherdPane /><Runs /></AgentRunsProvider>
  </MinutesCorrectChatProvider></PostMeetingExtrasProvider></MinutesJobProvider></PaneLayoutProvider>
)
const installed = (provides: string[]) => [{ name: "any-chat", installed: true, detailCode: null, provides, settings: [] }]
const item = () => screen.queryByRole("button", { name: "チャットから議事録を作成" })
const emit = (event: string, payload: unknown) => act(async () => handlers().onEvent({ event, payload }))
const close = (code = 0) => act(async () => handlers().onClose({ code, signal: null }))
const fetched = (fields = {}) => emit("chat_minutes_fetched", { connector: "any-chat", ok: true, threads: 2, messages: 5, restarted: null, ...fields })
const fetchFailed = () => emit("chat_minutes_fetched", { connector: "any-chat", ok: false, detail_code: "auth_failed", message: "認証に失敗しました" })
const minutes = (date: string) => `1_Communication/Minutes/${date.replaceAll("-", "")}_チャット.md`
const day = (date: string, outcome: string, extra = {}) =>
  emit("chat_minutes_day", { date, outcome, reason: null, path: outcome === "created" || outcome === "rebuilt" ? minutes(date) : null, ...extra })
const finished = (status: string, reason: string | null = null) => emit("chat_minutes_finished", { status, reason })
const records = () => mock.diagnostic.mock.calls.map(([f]) => f).filter((f) => f.event === "chat_minutes")

async function open() {
  const view = render(tree())
  await screen.findByRole("button", { name: "チャットから議事録を作成" })
  return view
}
async function begin() {
  const user = userEvent.setup()
  const view = await open()
  await user.click(item()!)
  return { user, ...view }
}

beforeEach(() => {
  mock.connectors.mockResolvedValue(installed(["conversations"]))
})
afterEach(() => {
  cleanup()
  applyLanguage("ja")
  mock.runs.length = 0
  mock.selection = []
  mock.project = { name: "ProjA", path: "/proj/a" }
  vi.clearAllMocks()
})

describe("項目を出す条件", () => {
  it("AC-1: 会話を取り込める connector が無い・一覧を読めないときは出ない", async () => {
    mock.connectors.mockResolvedValue(installed(["notify"]))
    render(tree())
    await act(async () => {})
    expect(item()).toBeNull()
    expect(records()).toEqual([])
    cleanup()

    mock.connectors.mockRejectedValue(new Error("boom"))
    render(tree())
    await act(async () => {})
    expect(item()).toBeNull()
    expect(records()).toEqual([{ event: "chat_minutes", chat_action: "list_failed" }])
  })
})

describe("実行と結果", () => {
  it("AC-5: 押すとすぐ始まり、進み具合が出て、できた議事録が全部並び、押すと開く", async () => {
    const { user } = await begin()
    expect(mock.runs).toHaveLength(1)
    expect(screen.getByText("会話を取り込んでいます…")).toBeTruthy()
    expect(screen.getByText(/書き足した内容は消えます/)).toBeTruthy()
    expect(screen.getByTestId("runs").textContent).toBe("/proj/a::meeting::chat|making-chat-minutes|running")

    await fetched()
    await emit("chat_minutes_started", { pending: ["2026-12-10", "2026-12-11", "2026-12-12"], skipped_runs: 0 })
    expect(screen.getByText("議事録を作っています…（1 / 3 日）")).toBeTruthy()
    await day("2026-12-10", "created")
    expect(screen.getByText("議事録を作っています…（2 / 3 日）")).toBeTruthy()
    await day("2026-12-11", "rebuilt")
    await day("2026-12-12", "skipped", { reason: "nothing_decided" })
    await finished("completed")
    await close()

    expect(screen.getByText("チャットの議事録の作成が終わりました。")).toBeTruthy()
    expect(screen.getByText("any-chat: 2 スレッド（5 件）を取り込みました")).toBeTruthy()
    expect(screen.getByText("2026-12-12: 決定も依頼も無いので、議事録は作りませんでした")).toBeTruthy()
    expect(screen.getByTestId("runs").textContent).toContain("finished")
    await user.click(screen.getByRole("button", { name: /20261211_チャット.md/ }))
    expect(await screen.findByText(`本文 ${minutes("2026-12-11")}`)).toBeTruthy()
    expect(records()).toEqual([
      { event: "chat_minutes", chat_action: "requested" },
      { event: "chat_minutes", chat_action: "finished", chat_outcome: "completed", fetched_count: 1, fetch_failed_count: 0, made_count: 2, failed_count: 0, code: 0 },
    ])
  })

  it("AC-6: 増えた会話が無ければ、失敗にせずそう出す", async () => {
    await begin()
    await fetched({ threads: 0, messages: 0 })
    await emit("chat_minutes_started", { pending: [], skipped_runs: 0 })
    await finished("nothing_new")
    await close()
    expect(screen.getByRole("status").textContent).toBe("増えた会話はありませんでした。議事録は変えていません。")
  })

  it("AC-7: 一部の日だけ失敗したら、できた議事録と失敗した日・理由を出し、もう一度実行できる", async () => {
    const { user } = await begin()
    await fetched()
    await emit("chat_minutes_started", { pending: ["2026-12-10", "2026-12-11"], skipped_runs: 1 })
    await day("2026-12-10", "created")
    await day("2026-12-11", "failed", { reason: "empty", message: "議事録を作れませんでした" })
    await finished("failed", "days_failed")
    await close(1)
    expect(screen.getByRole("button", { name: /20261210_チャット.md/ })).toBeTruthy()
    expect(screen.getByText("2026-12-11: 議事録を作れませんでした（empty）")).toBeTruthy()
    expect(screen.getByText(/1 回分を読めず/)).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "もう一度実行" }))
    expect(mock.runs).toHaveLength(2)
    expect(screen.queryByText("2026-12-11: 議事録を作れませんでした（empty）")).toBeNull()
  })

  it("AC-4: 取り込みの失敗は、議事録の側が成功・変化なしでも失敗として理由を出す", async () => {
    await begin()
    await fetchFailed()
    await emit("chat_minutes_started", { pending: [], skipped_runs: 0 })
    await finished("nothing_new")
    await close(1)
    expect(screen.getByText("会話を取り込めませんでした（any-chat）: 認証に失敗しました")).toBeTruthy()
    expect(screen.queryByText(/増えた会話はありませんでした/)).toBeNull()
    expect(records().at(-1)).toMatchObject({ chat_outcome: "failed", fetch_failed_count: 1, code: 1 })
  })

  it("終わりの行が来ないままプロセスが終わったら、失敗にする", async () => {
    await begin()
    await fetched()
    await close(1)
    expect(screen.getByText(/最後まで進みませんでした/)).toBeTruthy()
    expect(records().at(-1)).toMatchObject({ chat_outcome: "no_result" })
  })

  it("檻に入る前に止まったら、CLI が出した理由を出す", async () => {
    await begin()
    await fetched()
    await emit("error", { message: "Claude にログインしていません" })
    await close(1)
    expect(screen.getByText("Claude にログインしていません")).toBeTruthy()
  })

  it("前回までの記録を開けないときは、その理由を出す", async () => {
    await begin()
    await finished("failed", "state_blocked")
    await close(1)
    expect(screen.getByText(/前回までの記録を開けないので止めました/)).toBeTruthy()
  })

  it("英語でも結果を読める", async () => {
    applyLanguage("en")
    render(tree())
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: "Create minutes from chat" }))
    await fetched()
    await emit("chat_minutes_started", { pending: ["2026-12-10"], skipped_runs: 0 })
    expect(screen.getByText("Creating minutes… (day 1 of 1)")).toBeTruthy()
    await day("2026-12-10", "created")
    await finished("completed")
    await close()
    expect(screen.getByText("Finished creating minutes from chat.")).toBeTruthy()
  })
})

describe("寿命と排他", () => {
  const switchTo = async (rerender: (ui: React.ReactNode) => void, path: string) => {
    mock.project = { name: path, path }
    rerender(tree())
    await act(async () => {})
  }

  it("AC-8: 別のプロジェクトへ移っても止まらず、戻ると進み具合も終わった結果も見える", async () => {
    const { rerender } = await begin()
    await switchTo(rerender, "/proj/b")
    expect(mock.cancel).not.toHaveBeenCalled()
    expect(screen.queryByText("会話を取り込んでいます…")).toBeNull()
    await switchTo(rerender, "/proj/a")
    expect(screen.getByText("会話を取り込んでいます…")).toBeTruthy()

    await switchTo(rerender, "/proj/b")
    await emit("chat_minutes_started", { pending: ["2026-12-10"], skipped_runs: 0 })
    await day("2026-12-10", "created")
    await finished("completed")
    await close()
    await switchTo(rerender, "/proj/a")
    expect(screen.getByRole("button", { name: /20261210_チャット.md/ })).toBeTruthy()
  })

  it("実行中に閉じても止まらず、項目から進み具合に戻れる。終わった結果を閉じると、次は新しく始まる", async () => {
    const { user } = await begin()
    await user.click(screen.getByRole("button", { name: "会議コックピットに戻る" }))
    expect(mock.cancel).not.toHaveBeenCalled()
    await user.click(screen.getByRole("button", { name: "チャットから議事録を作成中" }))
    expect(mock.runs).toHaveLength(1)
    await finished("nothing_new")
    await close()
    await user.click(screen.getByRole("button", { name: "会議コックピットに戻る" }))
    await user.click(item()!)
    expect(mock.runs).toHaveLength(2)
  })

  it("「外部の記録から」の表示を閉じても、まだ見ていないチャットの結果は残る", async () => {
    const { user } = await begin()
    await user.click(screen.getByRole("button", { name: "会議コックピットに戻る" }))
    await user.click(screen.getByRole("button", { name: "外部の記録から議事録を作成" }))
    await fetchFailed()
    await finished("nothing_new")
    await close(1)
    await user.click(screen.getByRole("button", { name: "会議コックピットに戻る" }))
    await user.click(screen.getByRole("button", { name: "チャットの議事録の結果を見る" }))
    expect(screen.getByText(/認証に失敗しました/)).toBeTruthy()
    expect(mock.runs).toHaveLength(1)
  })

  it("AC-8: 同じプロジェクトで別の議事録の作成が動いている間は始められない", async () => {
    mock.selection = ["/proj/a/memo.txt"]
    const user = userEvent.setup()
    await open()
    await user.click(screen.getByRole("button", { name: "外部の記録から議事録を作成" }))
    await user.click(screen.getByRole("button", { name: "議事録化を実行" }))
    await user.click(screen.getByRole("button", { name: "会議コックピットに戻る" }))
    expect(item()!.hasAttribute("disabled")).toBe(true)
  })

  it("AC-9: 停止すると止まり、できた分は残り、遅れて届いた行に影響されず、もう一度始められる", async () => {
    const { user } = await begin()
    await emit("chat_minutes_started", { pending: ["2026-12-10", "2026-12-11"], skipped_runs: 0 })
    await day("2026-12-10", "created")
    const old = handlers()
    await user.click(screen.getByRole("button", { name: "停止" }))
    expect(mock.cancel).toHaveBeenCalledTimes(1)
    expect(screen.getByText(/停止しました/)).toBeTruthy()
    expect(screen.getByRole("button", { name: /20261210_チャット.md/ })).toBeTruthy()

    await user.click(screen.getByRole("button", { name: "もう一度実行" }))
    await act(async () => old.onClose({ code: null, signal: 9 }))
    expect(mock.runs).toHaveLength(2)
    expect(screen.getByText("会話を取り込んでいます…")).toBeTruthy()
    expect(records().map((r) => r.chat_outcome ?? r.chat_action)).toEqual(["requested", "stopped", "requested"])
  })
})
