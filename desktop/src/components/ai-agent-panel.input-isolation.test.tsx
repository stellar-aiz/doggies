// @vitest-environment jsdom
// Issue #166: 入力欄の打鍵が会話履歴の再描画を起こさないこと（AC-1）、生成中の差分が確定済みの
// ターンを描き直さないこと（AC-2）と、入力の消去・復元が従来通りで別の会話へ混ざらないこと（AC-4）。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { AiAgentPanel as RawPanel } from "./ai-agent-panel"
import type { HuskyJobSnapshot } from "@/lib/husky-jobs"

const io = vi.hoisted(() => ({
  start: vi.fn(), send: vi.fn(), stop: vi.fn(), close: vi.fn(), waitClosed: vi.fn(), history: vi.fn(),
  jobs: new Map<string, HuskyJobSnapshot>(), bubbleRenders: 0, bubbleTexts: [] as unknown[],
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ path: "/proj/a", name: "A" }),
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
vi.mock("@/lib/chat-journal", () => ({ loadHuskyChats: io.history }))
vi.mock("@/lib/chat-delete", () => ({ deleteHuskyChat: vi.fn() }))
vi.mock("@/lib/husky-jobs", () => ({
  startHuskyChat: io.start, sendHuskyPrompt: io.send, stopHuskyTurn: io.stop, closeHuskyChat: io.close,
  waitHuskyClosed: io.waitClosed,
  listHuskyJobs: async (project: string) => [...io.jobs.values()].filter((j) => j.projectDir === project),
}))
// 履歴の各ターンの吹き出しが描かれた回数を数える。
vi.mock("@/components/ai-agent/chat-turn", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/ai-agent/chat-turn")>()
  return { ...actual, UserBubble: (props: Parameters<typeof actual.UserBubble>[0]) => { io.bubbleRenders++; io.bubbleTexts.push(props.children); return actual.UserBubble(props) } }
})

const Panel = () => <PaneLayoutProvider><WorkspaceFocusProvider><RawPanel /></WorkspaceFocusProvider></PaneLayoutProvider>
const composer = () => screen.getByPlaceholderText(/メッセージを入力/) as HTMLTextAreaElement
const sendButton = () => screen.getByRole("button", { name: "送信" }) as HTMLButtonElement

beforeAll(() => { Element.prototype.scrollIntoView = vi.fn() })
beforeEach(() => {
  io.jobs.clear(); io.bubbleRenders = 0; io.bubbleTexts = []
  io.history.mockResolvedValue([])
  io.start.mockImplementation(async (r) => {
    const job: HuskyJobSnapshot = { jobId: r.jobId, projectDir: r.projectDir, view: r.view, generation: 1,
      revision: 1, chatKey: r.chatKey ?? `sk1-${io.jobs.size}`, pid: 100, connection: "starting", warnings: [] }
    io.jobs.set(job.jobId, job); return job
  })
  io.send.mockImplementation(async (r) => {
    const job = io.jobs.get(r.jobId)!
    const next: HuskyJobSnapshot = { ...job, revision: job.revision + 1,
      turn: { requestId: r.requestId, view: r.view, status: "submitted", stopRequested: false } }
    io.jobs.set(r.jobId, next); return next
  })
  io.stop.mockResolvedValue(undefined); io.close.mockResolvedValue(undefined); io.waitClosed.mockResolvedValue(undefined)
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

async function open() {
  const user = userEvent.setup()
  render(<Panel />)
  await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
  return user
}

describe("Issue #166 入力欄の独立", () => {
  it("AC-1: 100 ターンの会話で連続入力しても、履歴は 1 度も描き直されない", async () => {
    const turns = Array.from({ length: 100 }, (_, i) => ({ run_id: `tk-${i}`, at: "now", prompt: `質問${i}`, reply: `回答${i}` }))
    io.history.mockResolvedValue([{ chat_key: "sk1-long", title: "長い会話", started_at: "now", turns }])
    const user = await open()
    await user.click(await screen.findByRole("button", { name: "長い会話" }))
    await screen.findByText("回答99")
    await user.click(composer())
    await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
    const before = io.bubbleRenders
    expect(before).toBeGreaterThanOrEqual(100)
    await user.type(composer(), "長い会話でも遅れずに入力できる")
    expect(composer().value).toBe("長い会話でも遅れずに入力できる")
    expect(io.bubbleRenders - before).toBe(0)
  })

  it("AC-4: 文字が無い間は送信できず、送信に成功すると入力欄を空にする", async () => {
    const user = await open()
    expect(sendButton().disabled).toBe(true)
    await user.type(composer(), "   ")
    expect(sendButton().disabled).toBe(true)
    await user.type(composer(), "調べて")
    expect(sendButton().disabled).toBe(false)
    await user.click(sendButton())
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(1))
    expect(io.send.mock.calls[0][0].text).toBe("調べて")
    expect(composer().value).toBe("")
  })

  it("AC-4: 会話を切り替えると入力中の文字を持ち越さない", async () => {
    const user = await open()
    await user.type(composer(), "書きかけ")
    await user.click(sendButton())
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(1))
    await user.type(composer(), "次の書きかけ")
    await user.click(screen.getByRole("button", { name: "新しい会話" }))
    expect(composer().value).toBe("")
  })

  it("AC-4: 開いている会話を選び直すと、入力中の文字はその会話の下書き（なければ空）へ戻る", async () => {
    const user = await open()
    await user.type(composer(), "調べて")
    await user.click(sendButton())
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(1))
    await user.type(composer(), "書きかけ")
    await user.click(screen.getByRole("button", { name: "調べて" }))
    expect(composer().value).toBe("")
  })

  it("AC-4: 送れなかった依頼の復元は、その会話を開いているときだけ入力欄へ出て、別の会話の入力を上書きしない", async () => {
    const user = await open()
    await user.type(composer(), "調べて")
    await user.click(sendButton())
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(1))
    await user.click(screen.getByRole("button", { name: "新しい会話" }))
    await user.type(composer(), "別の会話の下書き")
    const [id, job] = [...io.jobs.entries()][0]
    await act(async () => {
      io.jobs.set(id, { ...job, revision: job.revision + 1, turn: { ...job.turn!, status: "ready", result: { stop_result: "not_sent" } } })
      await new Promise((r) => setTimeout(r, 300))
    })
    expect(composer().value).toBe("別の会話の下書き")
    await user.click(screen.getByRole("button", { name: "調べて" }))
    expect(composer().value).toBe("調べて")
  })
})

describe("Issue #166 会話履歴の描画", () => {
  it("AC-2: 生成中の回答に差分が届くと回答は更新され、確定済みのターンは描き直されない", async () => {
    const turns = Array.from({ length: 3 }, (_, i) => ({ run_id: `tk-${i}`, at: "now", prompt: `質問${i}`, reply: `回答${i}` }))
    io.history.mockResolvedValue([{ chat_key: "sk1-long", title: "長い会話", started_at: "now", turns }])
    const user = await open()
    await user.click(await screen.findByRole("button", { name: "長い会話" }))
    await screen.findByText("回答2")
    await user.type(composer(), "続き")
    await user.click(sendButton())
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(1))
    await act(async () => { await new Promise((r) => setTimeout(r, 300)) })
    const settled = () => io.bubbleTexts.filter((text) => typeof text === "string" && text.startsWith("質問")).length
    const before = settled()
    const [id] = [...io.jobs.keys()]
    for (const text of ["途中1", "途中1 途中2", "途中1 途中2 途中3"]) {
      await act(async () => {
        const job = io.jobs.get(id)!
        io.jobs.set(id, { ...job, revision: job.revision + 1, turn: { ...job.turn!, status: "streaming", text } })
        await new Promise((r) => setTimeout(r, 300))
      })
      expect(await screen.findByText(text)).toBeTruthy()
    }
    expect(screen.getByText("回答0")).toBeTruthy()
    expect(settled() - before).toBe(0)
  })
})
