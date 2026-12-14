// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { AiAgentPanel as RawPanel } from "./ai-agent-panel"
import { applyLanguage } from "@/lib/i18n"
import type { HuskyJobSnapshot } from "@/lib/husky-jobs"

const io = vi.hoisted(() => ({
  start: vi.fn(), send: vi.fn(), stop: vi.fn(), close: vi.fn(), waitClosed: vi.fn(), history: vi.fn(), remove: vi.fn(),
  jobs: new Map<string, HuskyJobSnapshot>(), project: { path: "/proj/a", name: "A" }, paths: [] as string[],
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => io.project,
  useSelectedPaths: () => ({ paths: io.paths, toggle: vi.fn(), clear: () => { io.paths = [] }, openTree: vi.fn() }),
}))
vi.mock("@/hooks/use-project-type", () => ({ useProjectType: () => null }))
vi.mock("@/components/ai-agent/shepherd-pane", () => ({ ShepherdPane: () => <div /> }))
vi.mock("@/components/ai-agent/doberman-pane", () => ({ DobermanPane: () => <div /> }))
vi.mock("@/hooks/useDobermanChat", async (importOriginal) => ({ ...await importOriginal<typeof import("@/hooks/useDobermanChat")>(), useDobermanTabNotice: () => ({ count: 0, label: "" }) }))
vi.mock("@/components/markdown-text", () => ({ MarkdownText: ({ children }: { children?: string }) => <div>{children}</div> }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: () => Promise.resolve() }))
vi.mock("@/lib/binds", () => ({ listBinds: () => Promise.resolve({ pending: [] }), approveBind: vi.fn() }))
vi.mock("@/lib/project-files", () => ({ readProjectFile: vi.fn(), listMinutes: () => Promise.resolve([]), writeProjectFile: vi.fn() }))
vi.mock("@/lib/chat-journal", async () => (await import("@/test/husky-history-mock")).huskyHistoryMock(io.history))
vi.mock("@/lib/chat-delete", () => ({ deleteHuskyChat: io.remove }))
vi.mock("@/lib/husky-jobs", () => ({
  startHuskyChat: io.start, sendHuskyPrompt: io.send, stopHuskyTurn: io.stop, closeHuskyChat: io.close,
  waitHuskyClosed: io.waitClosed,
  listHuskyJobs: async (project: string) => [...io.jobs.values()].filter((j) => j.projectDir === project),
}))
const Panel = () => <PaneLayoutProvider><WorkspaceFocusProvider><RawPanel /></WorkspaceFocusProvider></PaneLayoutProvider>
beforeAll(() => { Element.prototype.scrollIntoView = vi.fn() })
beforeEach(() => {
  io.jobs.clear(); io.paths = []; io.project = { path: "/proj/a", name: "A" }
  io.history.mockResolvedValue([])
  io.start.mockImplementation(async (r) => {
    const existing = io.jobs.get(r.jobId)
    if (existing && existing.connection !== "closed") return existing
    const job: HuskyJobSnapshot = { jobId: r.jobId, projectDir: r.projectDir, view: r.view, generation: (existing?.generation ?? 0) + 1,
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
  io.remove.mockResolvedValue(undefined)
})
afterEach(() => { cleanup(); vi.clearAllMocks() })
const composer = () => screen.getByPlaceholderText(/メッセージを入力/)
async function open() {
  const user = userEvent.setup()
  const mounted = render(<Panel />)
  await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
  return { user, ...mounted }
}
async function send(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.type(composer(), text)
  await user.click(screen.getByRole("button", { name: "送信" }))
  await waitFor(() => expect(io.send).toHaveBeenCalled())
}
async function update(patch: Partial<HuskyJobSnapshot>, id = [...io.jobs.keys()].at(-1)!) {
  const job = io.jobs.get(id)!
  await act(async () => { io.jobs.set(id, { ...job, ...patch, revision: job.revision + 1 }); await new Promise((r) => setTimeout(r, 300)) })
}
describe("Husky conversation client", () => {
  it("共通ランチャーから戻ると元の下書きとおすすめ操作へのフォーカスを復元する", async () => {
    const { user } = await open()
    await user.type(composer(), "相談したい内容")
    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    expect(document.activeElement).toBe(screen.getByPlaceholderText(/需要予測モデルの精度改善/))
    expect(io.send).not.toHaveBeenCalled()
    await user.click(screen.getByRole("button", { name: "戻る" }))
    expect((composer() as HTMLTextAreaElement).value).toBe("相談したい内容")
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "おすすめ操作" }))
  })

  it("共通ランチャーの選択パスを一度だけ送信し、未選択なら添付欄を送らない", async () => {
    io.paths = ["2_Data/report.md", "3_Work/notes"]
    const { user } = await open()
    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    expect(screen.getByText("report.md")).toBeTruthy()
    expect(screen.getByText("notes")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "開始する" }))
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(1))
    const sent = io.send.mock.calls[0][0].text as string
    expect(sent).toBe("/project-knowledge\n\n対象パス:\n- 2_Data/report.md\n- 3_Work/notes")
    expect(sent.match(/対象パス:/g)).toHaveLength(1)

    await user.click(screen.getByRole("button", { name: "新しい会話" }))
    // 1 本目の会話の行もランチャーと同じ題名になるので、おすすめ操作の一覧から押す。
    await user.click(within(screen.getByRole("list", { name: "おすすめ操作一覧" })).getByRole("button", { name: "案件の学びのまとめ" }))
    await user.click(screen.getByRole("button", { name: "開始する" }))
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(2))
    expect(io.send.mock.calls[1][0].text).toBe("/project-knowledge")
  })
  it("does not start on viewing history or focusing the composer (#174 AC-4)", async () => {
    io.history.mockResolvedValue([{ chat_key: "sk1-saved", title: null, started_at: "2026-12-01T00:00:00Z", resumable: false,
      turns: [{ run_id: "tk1-a", at: "2026-12-01T00:00:00Z", prompt: "読み返す依頼", reply: "保存済みの答え" }] }])
    const { user } = await open()
    await user.click(await screen.findByText("無題の会話"))
    expect(await screen.findByText("保存済みの答え")).toBeTruthy()
    await user.click(composer())
    await new Promise((r) => setTimeout(r, 300))
    expect(io.start).not.toHaveBeenCalled()
    expect(io.send).not.toHaveBeenCalled()
  })
  it("refuses to continue a chat without resume info, keeping the draft and history (#174 AC-5)", async () => {
    io.history.mockResolvedValue([{ chat_key: "sk1-saved", title: "保存済み会話", started_at: "2026-12-01T00:00:00Z", resumable: false,
      turns: [{ run_id: "tk1-a", at: "2026-12-01T00:00:00Z", prompt: "読み返す依頼", reply: "保存済みの答え" }] }])
    const { user } = await open()
    await user.click(await screen.findByText("保存済み会話"))
    await user.type(composer(), "続きを")
    await user.click(screen.getByRole("button", { name: "送信" }))
    expect(await screen.findByText(/再開用の記録が無いため続けられません/)).toBeTruthy()
    expect(io.start).not.toHaveBeenCalled()
    expect((composer() as HTMLTextAreaElement).value).toBe("続きを")
    expect(screen.getByText("保存済みの答え")).toBeTruthy()
  })
  it("keeps the draft and shows the reason when the chat refuses before sending (#174 AC-5)", async () => {
    // 一覧では再開可能だったが、送信時の最新の記録で再開 ID が欠けていた（会話側が送る前に止める）。
    io.history.mockResolvedValue([{ chat_key: "sk1-saved", title: "保存済み会話", started_at: "2026-12-01T00:00:00Z", resumable: true,
      turns: [{ run_id: "tk1-a", at: "2026-12-01T00:00:00Z", prompt: "読み返す依頼", reply: "保存済みの答え" }] }])
    const { user } = await open()
    await user.click(await screen.findByText("保存済み会話"))
    await send(user, "続きを")
    const job = [...io.jobs.values()][0]
    const reason = "この会話は再開用の記録が無いため続けられません。本文は読み返せます。続きは新しいチャットで依頼してください。"
    await update({ connection: "closed", error: reason,
      turn: { ...job.turn!, status: "ready", result: { outcome: "not_sent", reason: "chat_not_resumable" } } })
    expect(await screen.findByText(/再開用の記録が無いため続けられません/)).toBeTruthy()
    expect((composer() as HTMLTextAreaElement).value).toBe("続きを")
    expect(screen.queryByText("続きを", { selector: "div" })).toBeNull()
    expect(screen.getByText("保存済みの答え")).toBeTruthy()
  })
  it("continues a resumable saved chat in the same conversation (#174 AC-5)", async () => {
    io.history.mockResolvedValue([{ chat_key: "sk1-saved", title: "保存済み会話", started_at: "2026-12-01T00:00:00Z", resumable: true,
      turns: [{ run_id: "tk1-a", at: "2026-12-01T00:00:00Z", prompt: "読み返す依頼", reply: "保存済みの答え" }] }])
    const { user } = await open()
    await user.click(await screen.findByText("保存済み会話"))
    await send(user, "続きを")
    expect(io.start.mock.calls[0][0].chatKey).toBe("sk1-saved")
  })
  it("sends stop before ready and restores only a confirmed not_sent draft with attachments", async () => {
    io.paths = ["notes.md"]
    const { user } = await open()
    await send(user, "調べて")
    await user.click(screen.getByRole("button", { name: "生成を停止" }))
    expect(io.stop).toHaveBeenCalledTimes(1)
    expect(io.close).not.toHaveBeenCalled()
    const job = [...io.jobs.values()][0]
    await update({ turn: { ...job.turn!, status: "ready", result: { stop_result: "not_sent" } } })
    expect((composer() as HTMLTextAreaElement).value).toBe("調べて")
    expect(screen.getByText("notes.md")).toBeTruthy()
    expect(screen.queryByText("調べて", { selector: "div" })).toBeNull()
    await user.clear(composer()); await user.type(composer(), "訂正")
    await update({ title: "後着タイトル" })
    expect((composer() as HTMLTextAreaElement).value).toBe("訂正")
    await user.click(screen.getByRole("button", { name: "送信" }))
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(2))
    expect((io.send.mock.calls[1][0].text as string).match(/- notes\.md/g)).toHaveLength(1)
  })
  it("Escape stops the visible chat once and ignores a hidden Husky pane", async () => {
    const { user } = await open(); await send(user, "調べて")
    await act(async () => {
      fireEvent.keyDown(composer(), { key: "Escape" })
      fireEvent.keyDown(composer(), { key: "Escape" })
      await Promise.resolve()
    })
    expect(io.stop).toHaveBeenCalledTimes(1)
    await user.click(screen.getByRole("tab", { name: /ドーベルマン/ }))
    await act(async () => { fireEvent.keyDown(window, { key: "Escape" }); await Promise.resolve() })
    expect(io.stop).toHaveBeenCalledTimes(1)
  })
  it("Escape stops a launcher turn while only the stop button is shown", async () => {
    const { user } = await open()
    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    await user.click(screen.getByRole("button", { name: "開始する" }))
    await waitFor(() => expect(io.send).toHaveBeenCalledTimes(1))
    expect(screen.getByRole("button", { name: "生成を停止" })).toBeTruthy()
    await act(async () => { fireEvent.keyDown(window, { key: "Escape" }); await Promise.resolve() })
    expect(io.stop).toHaveBeenCalledTimes(1)
  })
  it("keeps the stopped response and sends the next explicit prompt on the same job", async () => {
    const { user } = await open(); await send(user, "first")
    const first = [...io.jobs.values()][0]
    await update({ connection: "ready", turn: { ...first.turn!, turnKey: "tk1-one", status: "ready", result: { text: "途中の回答", stopped: true, stop_result: "stopped" } } })
    expect(screen.getByText("途中の回答")).toBeTruthy()
    await send(user, "second")
    expect(io.send.mock.calls).toHaveLength(2)
    expect(io.send.mock.calls[1][0].jobId).toBe(io.send.mock.calls[0][0].jobId)
    expect(io.send.mock.calls[1][0]).not.toHaveProperty("resumeSessionId")
  })
  it("shows growing provisional text and applies a completion block only once at settlement", async () => {
    const { user } = await open(); await send(user, "question")
    const job = [...io.jobs.values()][0]
    const view = { ...(job.turn!.view as object), completionBlock: { type: "markdown", text: "完成カード" } }
    await update({ turn: { ...job.turn!, view, turnKey: "tk1-one", status: "streaming", text: "途中" } })
    expect(screen.getByText("途中")).toBeTruthy()
    expect(screen.getByText("生成中")).toBeTruthy()
    expect(screen.queryByText("完成カード")).toBeNull()
    await update({ turn: { ...job.turn!, view, turnKey: "tk1-one", status: "streaming", text: "途中の回答" } })
    expect(screen.queryByText("途中", { exact: true })).toBeNull()
    expect(screen.getAllByText("途中の回答")).toHaveLength(1)
    await update({ turn: { ...job.turn!, view, turnKey: "tk1-one", status: "ready", text: "途中の回答",
      result: { text: "確定回答", stop_result: "completed" } } })
    expect(screen.queryByText("生成中")).toBeNull()
    expect(screen.queryByText("途中の回答")).toBeNull()
    expect(screen.getAllByText("完成カード")).toHaveLength(1)
  })
  it("#3103 shows the provider retry from the snapshot and returns to the working display when it clears", async () => {
    const { user } = await open(); await send(user, "question")
    const job = [...io.jobs.values()][0]
    await update({ turn: { ...job.turn!, status: "streaming", retry: { attempt: 2, maxAttempts: 10, cause: "no_response" } } })
    expect(screen.getByText("応答を待っています・再試行中（2/10）。ネットワークを確認してください。")).toBeTruthy()
    await update({ turn: { ...job.turn!, status: "streaming", text: "戻った", retry: null } })
    expect(screen.queryByText(/再試行中/)).toBeNull()
  })
  it("marks a stopped fragment and discards a failed or unconfirmed fragment", async () => {
    const { user } = await open(); await send(user, "question")
    const job = [...io.jobs.values()][0]
    await update({ turn: { ...job.turn!, status: "streaming", text: "断片" } })
    expect(screen.getByText("断片")).toBeTruthy()
    await update({ turn: { ...job.turn!, status: "ready", text: "断片",
      result: { text: "断片", stopped: true, stop_result: "stopped" } } })
    expect(screen.getByText("停止しました。途中の回答を保持しています。")).toBeTruthy()
    await send(user, "next")
    const next = [...io.jobs.values()][0]
    await update({ turn: { ...next.turn!, status: "streaming", text: "未確定" } })
    expect(screen.getByText("未確定")).toBeTruthy()
    await update({ turn: { ...next.turn!, status: "error", text: "未確定",
      result: { text: "未確定" } } })
    expect(screen.queryByText("未確定")).toBeNull()
    expect(screen.getByText("断片")).toBeTruthy()
  })
  it("shows the limit reason, incomplete work and a new-request path", async () => {
    const { user } = await open(); await send(user, "調べて")
    const job = [...io.jobs.values()][0]
    await update({ turn: { ...job.turn!, status: "ready", text: "途中の結論",
      result: { text: "途中の結論", stopped: true, stop_result: "limit", limit_name: "max_duration_seconds" } } })
    expect(screen.getByText("途中の結論")).toBeTruthy()
    expect(screen.getByText("実行時間の上限に達したため停止しました。")).toBeTruthy()
    expect(screen.getByText("この回答と作成途中の成果物は未完了です。確認し、続ける場合は新しい依頼を入力してください。")).toBeTruthy()
    await send(user, "続けて")
    expect(screen.getByText("続けて")).toBeTruthy()
  })
  it("起動前の予告は見出し 1 行に畳み、押すと影響と対処の全文を開く（#3097 AC-3）", async () => {
    const { user } = await open(); await send(user, "question")
    await update({ warnings: [
      { title: "長命トークンが未設定です", impact: "回転する資格情報で走ります。", remedy: "設定に貼り付けてください。" },
      { impact: "見出しを持たない予告の影響。", remedy: "その対処。" },
    ] })
    const titled = screen.getByText("長命トークンが未設定です").closest("details") as HTMLDetailsElement
    const untitled = screen.getByText("見出しを持たない予告の影響。").closest("details") as HTMLDetailsElement
    expect(titled.open).toBe(false)
    expect(untitled.open).toBe(false)
    expect(untitled.querySelector("summary")?.textContent).toBe("見出しを持たない予告の影響。")
    await user.click(titled.querySelector("summary")!)
    await user.click(untitled.querySelector("summary")!)
    expect(titled.open).toBe(true)
    expect(untitled.open).toBe(true)
    expect(titled.querySelector("p")?.textContent).toBe("回転する資格情報で走ります。 設定に貼り付けてください。")
    expect(untitled.querySelector("p")?.textContent).toBe("見出しを持たない予告の影響。 その対処。")
    await user.click(titled.querySelector("summary")!)
    expect(titled.open).toBe(false)
  })
  it("起動前の予告の全文は強調を太字、コマンド名を等幅で描き、見出しは文字のまま出す（#3105 AC-3）", async () => {
    const { user } = await open(); await send(user, "question")
    await update({ warnings: [{ impact: "`doggies doctor env` を確かめる。", remedy: "**シェルの rc に `export` しないでください**。" }] })
    const details = screen.getByText("`doggies doctor env` を確かめる。").closest("details") as HTMLDetailsElement
    await user.click(details.querySelector("summary")!)
    const body = details.querySelector("p")!
    expect(body.querySelector("strong")?.textContent).toBe("シェルの rc に export しないでください")
    expect(body.textContent).toBe("doggies doctor env を確かめる。 シェルの rc に export しないでください。")
  })
  it("起動前の予告は会話の先頭に在り、送った発言より前に並ぶ。予告が無ければ何も出さない（#3124 AC-3/AC-4）", async () => {
    const { user } = await open()
    await user.click(composer())
    await waitFor(() => expect(io.start).toHaveBeenCalled())
    expect(document.querySelector("details")).toBeNull()
    await update({ warnings: [{ title: "長命トークンが未設定です", impact: "影響。", remedy: "対処。" }] })
    const note = () => screen.getByText("長命トークンが未設定です").closest("details") as HTMLDetailsElement
    const viewport = note().closest("[data-scroll-viewport]")!
    expect(viewport.firstElementChild).toBe(note())
    await send(user, "question")
    const sent = screen.getAllByText("question").find((node) => viewport.contains(node))!
    expect(note().compareDocumentPosition(sent) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
  it("rejects double sends within a conversation and permits another conversation", async () => {
    const { user } = await open(); await send(user, "first")
    fireEvent.change(composer(), { target: { value: "duplicate" } })
    fireEvent.keyDown(composer(), { key: "Enter" })
    expect(io.send).toHaveBeenCalledTimes(1)
    await user.click(screen.getByRole("button", { name: "新しい会話" }))
    await send(user, "parallel")
    expect(io.send).toHaveBeenCalledTimes(2)
    expect(io.send.mock.calls[1][0].jobId).not.toBe(io.send.mock.calls[0][0].jobId)
  })
  it("reattaches after unmount without closing or replaying and receives a late title", async () => {
    const first = await open(); await send(first.user, "reload question")
    first.unmount()
    expect(io.close).not.toHaveBeenCalled()
    const next = await open()
    await next.user.click(await screen.findByRole("button", { name: "reload question" }))
    expect(screen.getByRole("button", { name: "生成を停止" })).toBeTruthy()
    await next.user.click(screen.getByRole("button", { name: "生成を停止" }))
    expect(io.stop).toHaveBeenCalledTimes(1)
    const job = [...io.jobs.values()][0]
    await update({ connection: "ready", turn: { ...job.turn!, status: "ready", result: { text: "answer" } } })
    expect(screen.getByText("answer")).toBeTruthy()
    await update({ title: "late title" })
    expect(screen.getByRole("button", { name: "late title" })).toBeTruthy()
    expect(io.send).toHaveBeenCalledTimes(1)
  })
  it("merges history arriving before a live snapshot without duplicate rows or answers", async () => {
    const key = "sk1-history"
    io.history.mockResolvedValue([{ chat_key: key, title: "saved title", started_at: "now", turns: [
      { run_id: "tk1-old", at: "before", prompt: "old question", reply: "old answer" },
      { run_id: "tk1-current", at: "now", prompt: "current question", reply: "current answer" },
    ] }])
    io.jobs.set("owned", { jobId: "owned", generation: 1, projectDir: "/proj/a", view: { chatId: "work-new" },
      revision: 3, chatKey: key, pid: 100, connection: "ready", warnings: [], title: "saved title",
      turn: { requestId: "request", turnKey: "tk1-current", status: "ready", stopRequested: false,
        view: { chatId: "work-new", turnId: "request", text: "current question", title: "saved title" },
        result: { text: "current answer" } } })
    const { user } = await open()
    await waitFor(() => expect(screen.getAllByRole("button", { name: "saved title" })).toHaveLength(1))
    await user.click(screen.getByRole("button", { name: "saved title" }))
    expect(screen.getAllByText("old answer")).toHaveLength(1)
    expect(screen.getAllByText("current answer")).toHaveLength(1)
    expect(io.start).not.toHaveBeenCalled()
  })
  it("never restores a deleted conversation from a retained closed snapshot after reload", async () => {
    const first = await open(); await send(first.user, "deleted conversation")
    const job = [...io.jobs.values()][0]
    await update({ connection: "closed", turn: { ...job.turn!, status: "ready", result: { text: "old answer" } } })
    first.unmount()
    // Deletion removed the authoritative record; the Rust retention cache still exists.
    io.history.mockResolvedValue([])
    const next = await open()
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 350)) })
    expect(screen.queryByRole("button", { name: "deleted conversation" })).toBeNull()
    expect(screen.queryByText("old answer")).toBeNull()
    const startsBefore = io.start.mock.calls.length
    await send(next.user, "new conversation")
    expect(io.send.mock.calls.at(-1)![0].text).toBe("new conversation")
    expect(io.start.mock.calls[startsBefore][0].chatKey).toBeUndefined()
    expect(io.start.mock.calls.at(-1)![0].jobId).not.toBe(job.jobId)
  })
  it("keeps errors visible and never replays a failed prompt", async () => {
    const { user } = await open(); await send(user, "first")
    await update({ connection: "closed", error: "child exited", turn: { ...[...io.jobs.values()][0].turn!, status: "error" } })
    expect(screen.getByRole("alert").textContent).toBe("child exited")
    expect((composer() as HTMLTextAreaElement).value).toBe("")
    await send(user, "new instruction")
    expect(io.send.mock.calls.map(([r]) => r.text)).toEqual(["first", "new instruction"])
    expect(io.start.mock.calls.at(-1)![0].chatKey).toBe("sk1-0")
  })
  it("shows why the conversation could not start, in English too (#3296)", async () => {
    const reason = "会話を始められません。プロジェクトのパスが長すぎます（Windows の 260 文字の上限）。プロジェクトを浅い場所へ移してください。"
    const { user } = await open(); await send(user, "first")
    await update({ connection: "closed", error: reason, turn: { ...[...io.jobs.values()][0].turn!, status: "error" } })
    expect(screen.getByRole("alert").textContent).toBe(reason)
    try {
      await act(async () => applyLanguage("en"))
      expect(screen.getByRole("alert").textContent).toBe(
        "The conversation cannot start because the project path is too long (Windows limits paths to 260 characters). Move the project to a shallower folder.")
    } finally { applyLanguage("ja") }
  })
  it("restores zero-turn and broken records as separate rows without starting processes", async () => {
    io.history.mockResolvedValue([
      { chat_key: "sk1-empty", title: "empty history", turns: [], started_at: "now" },
      { chat_key: "sk1-broken", title: "broken history", turns: [], started_at: "now", error: "chat_record_unreadable" },
    ])
    const { user } = await open()
    await user.click(await screen.findByRole("button", { name: "broken history" }))
    expect(screen.getByRole("alert").textContent).toBe("会話の記録を読み取れないため、この会話を続けられません。")
    expect(screen.queryByPlaceholderText(/メッセージを入力/)).toBeNull()
    expect(io.start).not.toHaveBeenCalled()
  })
  it("closes and waits before deleting an idle owned conversation", async () => {
    const { user } = await open(); await send(user, "delete me")
    const job = [...io.jobs.values()][0]
    await update({ connection: "ready", turn: { ...job.turn!, status: "ready", result: { text: "done" } } })
    await user.click(screen.getByRole("button", { name: "delete meのメニュー" }))
    await user.click(screen.getByRole("menuitem", { name: "削除" }))
    const dialog = screen.getByRole("dialog")
    await user.click(within(dialog).getByRole("button", { name: "削除" }))
    await waitFor(() => expect(io.remove).toHaveBeenCalledTimes(1))
    expect(io.close.mock.invocationCallOrder[0]).toBeLessThan(io.waitClosed.mock.invocationCallOrder[0])
    expect(io.waitClosed.mock.invocationCallOrder[0]).toBeLessThan(io.remove.mock.invocationCallOrder[0])
  })
})

describe("agent tab timing (Issue #213)", () => {
  it("records Shepherd → Doberman as one agent_tab row with the shown agents and an integer ms (AC-1)", async () => {
    const { recordAppDiagnostic } = await import("@/lib/app-log")
    const frames: FrameRequestCallback[] = []
    const raf = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => { frames.push(cb); return frames.length })
    const user = userEvent.setup()
    render(<Panel />)
    await user.click(screen.getByRole("tab", { name: /ドーベルマン/ }))
    const agentTab = () => vi.mocked(recordAppDiagnostic).mock.calls.filter(([f]) => f.event === "agent_tab")
    expect(agentTab()).toEqual([])
    act(() => { for (const cb of frames.splice(0)) cb(performance.now()) })
    expect(agentTab()).toEqual([[{ event: "agent_tab", from: "meeting", to: "plan", duration_ms: expect.any(Number) }]])
    expect(Number.isInteger(agentTab()[0][0].duration_ms)).toBe(true)
    raf.mockRestore()
  })
})
