// @vitest-environment jsdom
// Issue #383: 別の端末・作成元不明の会話は読めるが、入力欄の代わりに「この会話から新しく始める」を出す。
// 自分の会話はそのまま送れ、メニューからも分岐できる。分岐は fork-chat を呼び、作った会話を開くだけで送らない。
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest"
import { cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { AiAgentPanel as RawPanel } from "./ai-agent-panel"
import type { JournalChat, JournalTurn } from "@/lib/chat-journal"

const io = vi.hoisted(() => ({
  list: vi.fn(), turns: vi.fn(), fork: vi.fn(), start: vi.fn(), send: vi.fn(), project: { path: "/proj/a", name: "A" },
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
vi.mock("@/lib/chat-journal", () => ({ loadHuskyChats: io.list, loadHuskyChatTurns: io.turns }))
vi.mock("@/lib/chat-delete", () => ({ deleteHuskyChat: vi.fn() }))
vi.mock("@/lib/chat-fork", () => ({ forkChat: io.fork }))
vi.mock("@/lib/husky-jobs", () => ({
  startHuskyChat: io.start, sendHuskyPrompt: io.send, stopHuskyTurn: vi.fn(), closeHuskyChat: vi.fn(),
  waitHuskyClosed: vi.fn(), listHuskyJobs: async () => [],
}))

const Panel = () => <PaneLayoutProvider><WorkspaceFocusProvider><RawPanel /></WorkspaceFocusProvider></PaneLayoutProvider>
const today = new Date().toISOString().slice(0, 19)
const row = (chat_key: string, title: string, fork_reason: string | null, backend: "claude" | "codex" = "claude"): JournalChat =>
  ({ chat_key, title, started_at: today, turn_count: 1, backend, error: null, resumable: true, fork_reason })
const turn = (key: string): JournalTurn => ({ run_id: `tk1-${key}`, at: "x", prompt: `${key}の質問`, reply: `${key}の回答` })

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn()
  Element.prototype.hasPointerCapture = vi.fn(() => false)
  Element.prototype.setPointerCapture = vi.fn()
  Element.prototype.releasePointerCapture = vi.fn()
})
beforeEach(() => {
  io.list.mockResolvedValue([row("sk1-other", "別PCの会話", "other_client", "codex"), row("sk1-mine", "自分の会話", null)])
  io.turns.mockImplementation(async ({ chatKey }: { chatKey: string }) => [turn(chatKey)])
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

async function openChat(title: string) {
  const user = userEvent.setup()
  render(<Panel />)
  await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
  await user.click(await screen.findByRole("button", { name: title }))
  return user
}

it("別の端末の会話は読めるが、入力欄の代わりに理由・元の接続先・分岐の操作を出し、送らない", async () => {
  await openChat("別PCの会話")
  expect(await screen.findByText("sk1-otherの回答")).toBeTruthy()
  expect(screen.getByText(/別の端末または別の OS ユーザーが作ったため/)).toBeTruthy()
  expect(screen.getByText(/元の接続先: Codex/)).toBeTruthy()
  expect(screen.getByRole("button", { name: "この会話から新しく始める" })).toBeTruthy()
  expect(screen.queryByPlaceholderText(/メッセージを入力/)).toBeNull()
  expect(io.start).not.toHaveBeenCalled()
})

it("キャンセルでは何も作らず、元の会話の表示も変えない", async () => {
  const user = await openChat("別PCの会話")
  await user.click(await screen.findByRole("button", { name: "この会話から新しく始める" }))
  const dialog = await screen.findByRole("dialog")
  expect(within(dialog).getByText("これまでの発言を引き継ぎます。元の会話は変更されません。")).toBeTruthy()
  await user.click(within(dialog).getByRole("button", { name: "キャンセル" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(io.fork).not.toHaveBeenCalled()
  expect(screen.getByText("sk1-otherの回答")).toBeTruthy()
})

it("接続先を選んで確定すると、新しい会話が 1 つだけでき、それを開く。依頼は送らない", async () => {
  io.fork.mockResolvedValue("sk1-new")
  const user = await openChat("別PCの会話")
  await user.click(await screen.findByRole("button", { name: "この会話から新しく始める" }))
  const dialog = await screen.findByRole("dialog")
  await user.click(within(dialog).getByLabelText("接続先"))
  await user.click(await screen.findByRole("option", { name: "Claude" }))
  io.list.mockResolvedValue([row("sk1-other", "別PCの会話", "other_client", "codex"), row("sk1-mine", "自分の会話", null),
    row("sk1-new", "別PCの会話", null)])
  await user.click(within(dialog).getByRole("button", { name: "新しく始める" }))
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(io.fork).toHaveBeenCalledTimes(1)
  expect(io.fork.mock.calls[0][0]).toMatchObject({ projectDir: "/proj/a", dog: "husky", source: "sk1-other", backend: "claude" })
  expect(await screen.findByText("sk1-newの回答")).toBeTruthy()
  expect(screen.getByPlaceholderText(/メッセージを入力/)).toBeTruthy()
  expect(io.start).not.toHaveBeenCalled()
  expect(io.send).not.toHaveBeenCalled()
})

it("作成に失敗したらダイアログに理由を出し、元の会話はそのまま", async () => {
  io.fork.mockRejectedValue(new Error("x"))
  const user = await openChat("別PCの会話")
  await user.click(await screen.findByRole("button", { name: "この会話から新しく始める" }))
  const dialog = await screen.findByRole("dialog")
  await user.click(within(dialog).getByRole("button", { name: "新しく始める" }))
  expect(await within(dialog).findByRole("alert")).toBeTruthy()
  expect(io.fork.mock.calls[0][0]).toMatchObject({ backend: "codex" }) // 既定は元の接続先
})

it("自分の会話は従来どおり入力でき、メニューからも新しく始められる", async () => {
  const user = await openChat("自分の会話")
  expect(await screen.findByText("sk1-mineの回答")).toBeTruthy()
  expect(screen.getByPlaceholderText(/メッセージを入力/)).toBeTruthy()
  expect(screen.queryByText(/ここからは続けられません/)).toBeNull()
  await user.click(screen.getByRole("button", { name: "自分の会話のメニュー" }))
  await user.click(await screen.findByRole("menuitem", { name: "この会話から新しく始める" }))
  expect(await screen.findByRole("dialog")).toBeTruthy()
})
