// @vitest-environment jsdom
// Issue #173: 会話一覧は本文なしで先に出し、最後の発言の年月でまとめる（Issue #412）。本文は会話を選んだときだけ取得する。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { AiAgentPanel as RawPanel } from "./ai-agent-panel"
import type { SavedChat, SavedTurn } from "@/lib/chat-journal"

const io = vi.hoisted(() => ({
  list: vi.fn(), turns: vi.fn(), remove: vi.fn(), project: { path: "/proj/a", name: "A" },
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => io.project,
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))
vi.mock("@/hooks/use-project-type", () => ({ useProjectType: () => null }))
vi.mock("@/components/ai-agent/shepherd-pane", () => ({ ShepherdPane: () => <div /> }))
vi.mock("@/components/ai-agent/doberman-pane", () => ({ DobermanPane: () => <div /> }))
vi.mock("@/hooks/useDobermanChat", async (importOriginal) => ({ ...await importOriginal<typeof import("@/hooks/useDobermanChat")>(), useDobermanTabNotice: () => ({ count: 0, label: "" }) }))
vi.mock("@/components/markdown-text", () => ({ MarkdownText: ({ children }: { children?: string }) => <div>{children}</div> }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: () => Promise.resolve() }))
vi.mock("@/lib/binds", () => ({ listBinds: () => Promise.resolve({ pending: [] }), approveBind: vi.fn() }))
vi.mock("@/lib/project-files", () => ({ readProjectFile: vi.fn(), listMinutes: () => Promise.resolve([]), writeProjectFile: vi.fn() }))
// io.turns は本文だけを返し、欠けの無い結果として包む。
vi.mock("@/lib/chat-journal", () => ({ loadChats: io.list, loadChatTurns: async (o: unknown) => ({ turns: await io.turns(o), complete: true }) }))
vi.mock("@/lib/chat-delete", () => ({ deleteChat: io.remove }))
vi.mock("@/lib/husky-jobs", () => ({
  startHuskyChat: vi.fn(), sendHuskyPrompt: vi.fn(), stopHuskyTurn: vi.fn(), closeHuskyChat: vi.fn(),
  waitHuskyClosed: vi.fn(), listHuskyJobs: async () => [],
}))

const Panel = () => <PaneLayoutProvider><WorkspaceFocusProvider><RawPanel /></WorkspaceFocusProvider></PaneLayoutProvider>
const pad = (n: number) => String(n).padStart(2, "0")
const now = new Date()
const year = now.getFullYear()
const month = now.getMonth() + 1
// 当月・当年の別の月（1 月なら前年 12 月になるので、その場合は年の見出しの下に入る）・前年。
const pastMonth = month === 1 ? { year: year - 1, month: 12 } : { year, month: month - 1 }
const at = (y: number, m: number, day = 1) => `${y}-${pad(m)}-${pad(day)}T09:00:00`
const row = (chat_key: string, title: string, updated_at: string): SavedChat =>
  ({ chat_key, title, updated_at, last_run_id: `tk1-${chat_key}`, backend: null, error: null })
const turn = (key: string, text: string): SavedTurn => ({ run_id: `tk1-${key}`, at: "x", outcome: "completed", prompt: text, reply: `${key}の回答` })

beforeAll(() => { Element.prototype.scrollIntoView = vi.fn() })
beforeEach(() => {
  io.project = { path: "/proj/a", name: "A" }
  // CLI は最後の発言の新しい順で返す（Issue #412）。
  io.list.mockResolvedValue([
    row("sk1-now2", "今月の別の会話", at(year, month, 3)),
    row("sk1-now", "今月の会話", at(year, month, 2)),
    row("sk1-past", "先月の会話", at(pastMonth.year, pastMonth.month, 28)),
    row("sk1-prev", "前年の会話", at(year - 1, 6)),
  ])
  io.turns.mockImplementation(async ({ chatKey }: { chatKey: string }) => [turn(chatKey, `${chatKey}の質問`)])
  io.remove.mockResolvedValue(undefined)
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

async function open(first = "今月の会話") {
  const user = userEvent.setup()
  const mounted = render(<Panel />)
  await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
  await screen.findByRole("button", { name: first })
  return { user, ...mounted }
}
// 見出しの名前は「ラベル + 件数」。
const heading = (label: string, count: number, expanded: boolean) =>
  screen.getByRole("button", { name: new RegExp(`^${label}\\s*${count}$`), expanded })

describe("Issue #173 会話一覧の年月まとめ", () => {
  it("AC-2: 当月だけが開き、過去の月・年を開いても本文は取得しない", async () => {
    const { user } = await open()
    expect(heading(`${year}年${month}月`, 2, true)).toBeTruthy()
    expect(screen.queryByRole("button", { name: "先月の会話" })).toBeNull()
    expect(screen.queryByRole("button", { name: "前年の会話" })).toBeNull()
    expect(io.list).toHaveBeenCalledTimes(1)

    if (pastMonth.year === year) await user.click(heading(`${year}年${pastMonth.month}月`, 1, false))
    await user.click(heading(`${year - 1}年`, pastMonth.year === year ? 1 : 2, false))
    if (pastMonth.year !== year) await user.click(heading(`${year - 1}年${pastMonth.month}月`, 1, false))
    await user.click(heading(`${year - 1}年6月`, 1, false))
    expect(screen.getByRole("button", { name: "先月の会話" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "前年の会話" })).toBeTruthy()
    expect(io.turns).not.toHaveBeenCalled()
  })

  it("AC-2: 月をまたいだ会話は最後の発言の月に 1 度だけ出る", async () => {
    io.list.mockResolvedValue([row("sk1-cross", "月越しの会話", at(year, month, 1))])
    await open("月越しの会話")
    expect(screen.getAllByRole("button", { name: "月越しの会話" })).toHaveLength(1)
  })
})

describe("Issue #173 本文の取得", () => {
  it("AC-3: 選んだ会話の本文だけを取得し、選び直しても取得し直さない", async () => {
    const { user } = await open()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    expect(await screen.findByText("sk1-nowの回答")).toBeTruthy()
    expect(io.turns).toHaveBeenCalledTimes(1)
    expect(io.turns.mock.calls[0][0]).toMatchObject({ projectDir: "/proj/a", chatKey: "sk1-now" })
    await user.click(screen.getByRole("button", { name: "今月の別の会話" }))
    expect(await screen.findByText("sk1-now2の回答")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    expect(screen.getByText("sk1-nowの回答")).toBeTruthy()
    expect(io.turns).toHaveBeenCalledTimes(2)
  })

  it("AC-3: 読み込み中は入力欄を出さず、連続して選んでも別の会話の本文が混ざらない", async () => {
    const pending = new Map<string, (turns: SavedTurn[]) => void>()
    io.turns.mockImplementation(({ chatKey }: { chatKey: string }) => new Promise((resolve) => pending.set(chatKey, resolve)))
    const { user } = await open()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    expect(screen.getByText("会話を読み込み中…")).toBeTruthy()
    expect(screen.queryByPlaceholderText(/メッセージを入力/)).toBeNull()
    await user.click(screen.getByRole("button", { name: "今月の別の会話" }))
    await act(async () => pending.get("sk1-now")!([turn("a", "最初の会話の質問")]))
    expect(screen.queryByText("最初の会話の質問")).toBeNull()
    await act(async () => pending.get("sk1-now2")!([turn("b", "二つ目の会話の質問")]))
    expect(screen.getByText("二つ目の会話の質問")).toBeTruthy()
    expect(screen.getByPlaceholderText(/メッセージを入力/)).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    expect(screen.getByText("最初の会話の質問")).toBeTruthy()
    expect(screen.queryByText("二つ目の会話の質問")).toBeNull()
  })

  it("AC-3: 案件を切り替えても前の案件の本文が混ざらない", async () => {
    let finish!: (turns: SavedTurn[]) => void
    io.turns.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    const { user, rerender } = await open()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    io.project = { path: "/proj/b", name: "B" }
    io.list.mockResolvedValue([row("sk1-now", "Bの会話", at(year, month, 5))])
    rerender(<Panel />)
    await screen.findByRole("button", { name: "Bの会話" })
    await act(async () => finish([turn("a", "Aの本文")]))
    await user.click(screen.getByRole("button", { name: "Bの会話" }))
    expect(await screen.findByText("sk1-nowの回答")).toBeTruthy()
    expect(screen.queryByText("Aの本文")).toBeNull()
    expect(io.turns.mock.calls.at(-1)![0]).toMatchObject({ projectDir: "/proj/b", chatKey: "sk1-now" })
  })

  it("AC-3: 読み込みに失敗したら再試行できる", async () => {
    io.turns.mockRejectedValueOnce(new Error("boom"))
    const { user } = await open()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    expect(await screen.findByText("会話の内容を読み込めませんでした")).toBeTruthy()
    expect(screen.queryByPlaceholderText(/メッセージを入力/)).toBeNull()
    await user.click(screen.getByRole("button", { name: "再試行" }))
    expect(await screen.findByText("sk1-nowの回答")).toBeTruthy()
    expect(io.turns).toHaveBeenCalledTimes(2)
  })

  it("AC-4: 本文の取得中に削除した会話は、遅れて届いた本文で復活しない", async () => {
    let finish!: (turns: SavedTurn[]) => void
    io.turns.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    const { user } = await open()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    await user.click(screen.getByRole("button", { name: "今月の会話のメニュー" }))
    await user.click(screen.getByRole("menuitem", { name: "削除" }))
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "削除" }))
    await waitFor(() => expect(io.remove).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByRole("button", { name: "今月の会話" })).toBeNull())
    await act(async () => finish([turn("a", "削除した会話の質問")]))
    expect(screen.queryByRole("button", { name: "今月の会話" })).toBeNull()
    expect(screen.queryByText("削除した会話の質問")).toBeNull()
  })
})

describe("Issue #412 保存済みのターンの終わり方", () => {
  it("停止は途中の回答と停止の表示で、失敗は途中の応答を回答として出さない", async () => {
    io.turns.mockResolvedValue([
      { ...turn("a", "止めた依頼"), outcome: "stopped", reply: "止める前の回答" },
      { ...turn("b", "上限の依頼"), outcome: "stopped", reply: "上限前の回答", stop_reason: "max_turns" },
      { ...turn("c", "失敗した依頼"), outcome: "failed", reply: "失敗前の断片" },
    ])
    const { user } = await open()
    await user.click(screen.getByRole("button", { name: "今月の会話" }))
    expect(await screen.findByText("止める前の回答")).toBeTruthy()
    expect(screen.getByText("停止しました。途中の回答を保持しています。")).toBeTruthy()
    expect(screen.getByText("実行回数の上限に達したため停止しました。")).toBeTruthy()
    expect(screen.getByText("失敗した依頼")).toBeTruthy()
    expect(screen.queryByText("失敗前の断片")).toBeNull()
  })
})
