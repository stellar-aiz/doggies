// @vitest-environment jsdom
// Issue #383: 一覧ではどの会話も今までどおり読めて入力できる。送ったときに Python が「元の会話には続けられない」と
// 止めたら（forkReason）、入力欄の代わりに「この会話から新しく始める」を出す。分岐は fork-chat を呼び、作った会話を
// 開いて送れなかった依頼を下書きに戻すだけで、送らない。自分の会話はメニューからも分岐できる。
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { AiAgentPanel as RawPanel } from "./ai-agent-panel"
import type { SavedChat, SavedTurn } from "@/lib/chat-journal"
import type { HuskyJobSnapshot } from "@/lib/husky-jobs"

const io = vi.hoisted(() => ({
  list: vi.fn(), turns: vi.fn(), fork: vi.fn(), start: vi.fn(), send: vi.fn(),
  jobs: new Map<string, HuskyJobSnapshot>(), project: { path: "/proj/a", name: "A" },
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => io.project,
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), refreshTree: vi.fn() }),
}))
vi.mock("@/hooks/use-project-type", () => ({ useProjectType: () => null }))
vi.mock("@/components/ai-agent/shepherd-pane", () => ({ ShepherdPane: () => <div /> }))
vi.mock("@/components/ai-agent/doberman-pane", () => ({ DobermanPane: () => <div /> }))
vi.mock("@/hooks/useDobermanChat", async (importOriginal) => ({ ...await importOriginal<typeof import("@/hooks/useDobermanChat")>(), useDobermanTabNotice: () => ({ count: 0, label: "" }) }))
vi.mock("@/components/markdown-text", () => ({ MarkdownText: ({ children }: { children?: string }) => <div>{children}</div> }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: () => Promise.resolve() }))
vi.mock("@/lib/binds", () => ({ listBinds: () => Promise.resolve({ pending: [] }), approveBind: vi.fn() }))
vi.mock("@/lib/project-files", () => ({ readProjectFile: vi.fn(), listMinutes: () => Promise.resolve([]), writeProjectFile: vi.fn() }))
vi.mock("@/lib/chat-journal", () => ({ loadChats: io.list, loadChatTurns: async (o: unknown) => ({ turns: await io.turns(o), complete: true }) }))
vi.mock("@/lib/chat-delete", () => ({ deleteChat: vi.fn() }))
vi.mock("@/lib/chat-fork", () => ({ forkChat: io.fork }))
vi.mock("@/lib/husky-jobs", () => ({
  startHuskyChat: io.start, sendHuskyPrompt: io.send, stopHuskyTurn: vi.fn(), closeHuskyChat: vi.fn(),
  waitHuskyClosed: vi.fn(), listHuskyJobs: async (project: string) => [...io.jobs.values()].filter((j) => j.projectDir === project),
}))

const Panel = () => <PaneLayoutProvider><WorkspaceFocusProvider><RawPanel /></WorkspaceFocusProvider></PaneLayoutProvider>
const today = new Date().toISOString().slice(0, 19)
const row = (chat_key: string, title: string): SavedChat =>
  ({ chat_key, title, updated_at: today, last_run_id: `tk1-${chat_key}`, backend: "codex", error: null })
const turn = (key: string): SavedTurn => ({ run_id: `tk1-${key}`, at: "x", outcome: "completed", prompt: `${key}の質問`, reply: `${key}の回答` })

beforeAll(() => { Element.prototype.scrollIntoView = vi.fn() })
beforeEach(() => {
  io.jobs.clear()
  io.list.mockResolvedValue([row("sk1-other", "別PCの会話"), row("sk1-mine", "自分の会話")])
  io.turns.mockImplementation(async ({ chatKey }: { chatKey: string }) => [turn(chatKey)])
  io.start.mockImplementation(async (r) => {
    const job: HuskyJobSnapshot = { jobId: r.jobId, projectDir: r.projectDir, view: r.view, generation: 1, revision: 1,
      chatKey: r.chatKey, pid: 100, connection: "starting", warnings: [] }
    io.jobs.set(job.jobId, job)
    return job
  })
  // 子は判定で止め、理由の名前を返して閉じる（Python の ForkRequired → Rust の forkReason）。
  io.send.mockImplementation(async (r) => {
    const job = io.jobs.get(r.jobId)!
    const next: HuskyJobSnapshot = { ...job, revision: job.revision + 1, connection: "closed", error: "別の端末の会話です",
      // 子は依頼を読む前に止めたので、Rust は待っていた依頼を未送信にする
      forkReason: "other_client", turn: { requestId: r.requestId, view: r.view, status: "ready", stopRequested: false,
        result: { outcome: "not_sent", stop_result: "not_sent" } } }
    io.jobs.set(r.jobId, next)
    return next
  })
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

async function openChat(title: string) {
  const user = userEvent.setup()
  render(<Panel />)
  await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
  await user.click(await screen.findByRole("button", { name: title }))
  await screen.findByText(/の回答$/)
  return user
}
async function sendRefused(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByPlaceholderText(/メッセージを入力/), "続きの依頼")
  await user.click(screen.getByRole("button", { name: "送信" }))
  await act(async () => { await new Promise((r) => setTimeout(r, 300)) })
  return screen.findByRole("button", { name: "この会話から新しく始める" })
}

it("一覧では判定せず入力でき、送ったときに止められたら入力欄の代わりに分岐の操作を出す", async () => {
  const user = await openChat("別PCの会話")
  expect(screen.getByPlaceholderText(/メッセージを入力/)).toBeTruthy()
  await sendRefused(user)
  expect(io.start.mock.calls[0][0]).not.toHaveProperty("backend") // 接続先は設定のもの
  expect(screen.getByText(/別の端末・別の OS ユーザーで作られたか/)).toBeTruthy()
  expect(screen.queryByText("別の端末の会話です")).toBeNull() // 子の文面（CLI 向け）は出さない
  expect(screen.queryByPlaceholderText(/メッセージを入力/)).toBeNull()
  expect(screen.getByText("sk1-otherの回答")).toBeTruthy()
})

it("接続先に続きが見つからなかった会話も、同じ分岐の操作をその理由の文で出す（Issue #387）", async () => {
  const refuse = io.send.getMockImplementation()!
  io.send.mockImplementation(async (r) => {
    const next = { ...(await refuse(r)), forkReason: "resume_state_missing" }
    io.jobs.set(r.jobId, next)
    return next
  })
  const user = await openChat("自分の会話")
  await sendRefused(user)
  expect(screen.getByText("この会話の続きが接続先に見つからなかったため、続けられません。")).toBeTruthy()
  expect(screen.queryByPlaceholderText(/メッセージを入力/)).toBeNull()
})

it("キャンセルでは何も作らない", async () => {
  const user = await openChat("別PCの会話")
  await user.click(await sendRefused(user))
  const dialog = await screen.findByRole("dialog")
  expect(within(dialog).getByText("これまでの発言を引き継ぎます。元の会話は変更されません。")).toBeTruthy()
  expect(within(dialog).queryByRole("combobox")).toBeNull() // 接続先は選ばせない
  await user.click(within(dialog).getByRole("button", { name: "キャンセル" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(io.fork).not.toHaveBeenCalled()
})

it("確定すると新しい会話を 1 つ作って開き、送れなかった依頼を下書きに戻す。送らない", async () => {
  io.fork.mockResolvedValue("sk1-new")
  const user = await openChat("別PCの会話")
  await user.click(await sendRefused(user))
  io.list.mockResolvedValue([row("sk1-new", "別PCの会話"), row("sk1-other", "別PCの会話"), row("sk1-mine", "自分の会話")])
  await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "新しく始める" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(io.fork).toHaveBeenCalledTimes(1)
  expect(io.fork.mock.calls[0][0]).toEqual({ repoRoot: expect.any(String), projectDir: "/proj/a", dog: "husky", source: "sk1-other" })
  expect(await screen.findByText("sk1-newの回答")).toBeTruthy()
  expect((screen.getByPlaceholderText(/メッセージを入力/) as HTMLTextAreaElement).value).toBe("続きの依頼")
  expect(io.send).toHaveBeenCalledTimes(1) // 元の会話への 1 回だけ（新しい会話へは送らない）
  expect(io.start).toHaveBeenCalledTimes(1)
})

it("作成に失敗したらダイアログに理由を出す", async () => {
  io.fork.mockRejectedValue(new Error("busy"))
  const user = await openChat("別PCの会話")
  await user.click(await sendRefused(user))
  const dialog = await screen.findByRole("dialog")
  await user.click(within(dialog).getByRole("button", { name: "新しく始める" }))
  expect(await within(dialog).findByRole("alert")).toBeTruthy()
})

it("自分の会話はメニューからも新しく始められる", async () => {
  const user = await openChat("自分の会話")
  await user.click(screen.getByRole("button", { name: "自分の会話のメニュー" }))
  await user.click(await screen.findByRole("menuitem", { name: "この会話から新しく始める" }))
  expect(await screen.findByRole("dialog")).toBeTruthy()
})
