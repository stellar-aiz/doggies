// @vitest-environment jsdom
// 整備欄の読み取り（#237）: 表示のために資料を数える sniff は起動せず、資料を数えない `doberman context-proposal --status` を契機ごとに
// 1 回起動する。重なっても単一化・終了後の予約はせず、最後に始めた読み取りの応答だけを採る。返事済みの提案や古い字数を、
// 後から届いた古い応答で戻さない。本物の WorkspaceFocusProvider と DobermanChatProvider に載せ、CLI の helper と applog
// だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useDobermanChat, type DobermanChatContextType } from "@/hooks/useDobermanChat"
import { useWorkspaceFocus, type WorkspaceFocusContextType } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import type { DobermanKeyContextSize, DobermanContextStatus, DobermanContextCheck, DobermanPatrolDue, DobermanWaiting } from "@/lib/doberman"

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void; reject: (error: unknown) => void }

const mock = vi.hoisted(() => ({
  due: [] as { projectDir: string; answer: Deferred<DobermanPatrolDue> }[],
  statusReads: [] as { projectDir: string; answer: Deferred<DobermanContextStatus> }[],
  helpers: [] as string[],
  log: [] as string[],
  results: {} as Record<string, { version: number }>,
  /** あれば会話の起動をこれが解けるまで止める（生成中の会話がある状態を作る、#249）。 */
  chatGate: undefined as Promise<void> | undefined,
}))
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => [] }))
vi.mock("@/hooks/useListenSession", () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock("@/hooks/useMinutesJob", () => ({ useMinutesJob: () => ({ results: mock.results }) }))
vi.mock("@/lib/doberman-jobs", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman-jobs")>(),
  startDobermanChat: async () => { if (mock.chatGate) await mock.chatGate; throw new Error("chat did not start") },
}))
vi.mock("@/lib/app-log", () => ({ appendAppLog: async (line: string) => { mock.log.push(line) } }))
vi.mock("@/lib/doberman", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/lib/doberman")>()
  const later = <T,>() => {
    let resolve!: (value: T) => void
    let reject!: (error: unknown) => void
    const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
    return { promise, resolve, reject }
  }
  // 起動した CLI の helper を名前で数える（表示用の sniff が別名で動いていないことを確かめる）。
  const counted = Object.fromEntries(Object.entries(original).map(([name, value]) =>
    [name, typeof value === "function" && name.startsWith("runDoberman") ? (...args: unknown[]) => { mock.helpers.push(name); return (value as (...a: unknown[]) => unknown)(...args) } : value]))
  return {
    ...counted,
    runDobermanPatrolDue: ({ projectDir }: { projectDir: string }) => {
      mock.helpers.push("runDobermanPatrolDue")
      const answer = later<DobermanPatrolDue>()
      mock.due.push({ projectDir, answer })
      return answer.promise
    },
    runDobermanContextStatus: ({ projectDir }: { projectDir: string }) => {
      mock.helpers.push("runDobermanContextStatus")
      const answer = later<DobermanContextStatus>()
      mock.statusReads.push({ projectDir, answer })
      return answer.promise
    },
    runDobermanListChats: async () => ({ conversations: [], invalid: [] }),
    runDobermanAutoPatrol: () => { mock.helpers.push("runDobermanAutoPatrol"); return { cancel: () => {} } },
  }
})

const wrapper = ({ children }: { children: ReactNode }) =>
  <WorkspaceFocusProvider><DobermanChatProvider>{children}</DobermanChatProvider></WorkspaceFocusProvider>
let view: { result: { current: { focus: WorkspaceFocusContextType; doberman: DobermanChatContextType } }; rerender: () => void }
const mount = () => { view = renderHook(() => ({ focus: useWorkspaceFocus(), doberman: useDobermanChat() }), { wrapper }) }
const doberman = () => view.result.current.doberman
const arrive = (path: string) => act(() => view.result.current.focus.selectProject(path))
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve() })
const size = (total: number): DobermanKeyContextSize => ({ files: { "charter.md": total }, total, limit: 5000, over: total > 5000, unreadable: [] })
const lastOf = <T extends { projectDir: string }>(list: T[], projectDir: string) => list.filter(row => row.projectDir === projectDir).at(-1)!
const readsOf = (projectDir: string) => mock.statusReads.filter(row => row.projectDir === projectDir)
const TIDY: DobermanWaiting = { kind: "tidy", chat_key: "sk1-pending", consent: "reply" }
const waitingTidy = { status: "proposed", chatKey: TIDY.chat_key, consent: "reply" }
const contextStatus = (over: Partial<DobermanContextStatus> = {}): DobermanContextStatus => ({
  key_context: size(0), waiting: [], ...over,
})
const answerRead = (read: { answer: Deferred<DobermanContextStatus> }, value: DobermanContextStatus) => act(async () => { read.answer.resolve(value) })
// 時期の答え。キーコンテクストの判定は、資料を調べ直した確認の答えにだけ載る（#249）。
const answerDue = (projectDir: string, reason: string, context?: DobermanContextCheck) => act(async () => {
  lastOf(mock.due, projectDir).answer.resolve({ due: false, reason, last: null, ...(context && { context }) })
})
const contextOf = (outcome: "ok" | "fail", extra: Partial<DobermanContextCheck> = {}): DobermanContextCheck =>
  outcome === "ok" ? { status: "none", waiting: [], ...extra } : { status: "failed", reason: "OSError" }
/** 資料を調べ直した到達（not_yet）の答えに、キーコンテクストの判定を載せて返す。 */
const answerContext = (projectDir: string, outcome: "ok" | "fail", extra: Partial<DobermanContextCheck> = {}) =>
  answerDue(projectDir, "not_yet", contextOf(outcome, extra))
const sniffHelpers = () => mock.helpers.filter(name => /sniff/i.test(name))

beforeEach(() => {
  mock.due = []
  mock.statusReads = []
  mock.helpers = []
  mock.log = []
  mock.results = {}
  mock.chatGate = undefined
})
afterEach(cleanup)

describe("到達と再訪（#237 AC-1）", () => {
  it.each(["disabled", "stopped_today", "recently_checked"])("%s でも台帳から返事待ちの整理案を復元する (#322)", async reason => {
    mount()
    arrive("/a")
    await answerDue("/a", reason)
    await answerRead(readsOf("/a")[0], contextStatus({ waiting: [TIDY] }))
    expect(doberman().tidyStatus["/a"]).toEqual(waitingTidy)
    expect(sniffHelpers()).toEqual([])
  })

  for (const [name, answer] of [
    ["変更なし・直近確認済み（recently_checked。キーコンテクストの判定も省く）", (dir: string) => answerDue(dir, "recently_checked")],
    ["初回・60 分経過後（not_yet）・判定 ok", (dir: string) => answerContext(dir, "ok")],
    ["初回・60 分経過後（not_yet）・判定 fail", (dir: string) => answerContext(dir, "fail")],
    ["時期の判定に失敗", (dir: string) => act(async () => { lastOf(mock.due, dir).answer.reject(new Error("closed")) })],
  ] as const) {
    it(`${name}: 時期の答え（キーコンテクストの判定を含む）の後に読み取りを 1 回だけ起動する。sniff は起動しない`, async () => {
      mount()
      arrive("/a")
      expect(readsOf("/a")).toHaveLength(0) // 判定が台帳に書き終えるまでは読まない
      await answer("/a")
      await waitFor(() => expect(readsOf("/a")).toHaveLength(1))
      await settle()
      expect(readsOf("/a")).toHaveLength(1)
      expect(mock.helpers.filter(name => name === "runDobermanAutoPatrol")).toEqual([]) // 反映が要らなければ本体を起こさない
      expect(sniffHelpers()).toEqual([])
    })
  }

  it("整備中（時期を尋ねない）・無効設定（due=false）では、表示のための読み取りは 1 回で、sniff は起動しない", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    arrive("/a")
    expect(mock.due).toHaveLength(0)
    await waitFor(() => expect(readsOf("/a")).toHaveLength(1)) // 到達の読み取り（整備中は時期を尋ねない）
    await settle()
    expect(readsOf("/a")).toHaveLength(1)
    arrive("/b")
    await answerDue("/b", "disabled")
    await waitFor(() => expect(readsOf("/b")).toHaveLength(1))
    expect(mock.helpers.filter(name => name === "runDobermanAutoPatrol")).toHaveLength(1) // 手動の整備の本体だけ
    expect(sniffHelpers()).toEqual([])
  })

  it("A → B → A の再訪は到達ごとに 1 回。滞在中に時間がたつだけでは読まない", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    try {
      mount()
      for (const dir of ["/a", "/b", "/a"]) {
        arrive(dir)
        await answerDue(dir, "recently_checked")
      }
      await settle()
      expect(readsOf("/a")).toHaveLength(2)
      expect(readsOf("/b")).toHaveLength(1)
      vi.setSystemTime(Date.now() + 61 * 60 * 1000)
      await settle()
      expect(readsOf("/a")).toHaveLength(2)
      expect(sniffHelpers()).toEqual([])
    } finally {
      vi.useRealTimers()
    }
  })

  it("読み取りの結果を案件ごとに持ち、失敗しても前回の結果を消さない", async () => {
    mount()
    arrive("/a")
    await answerContext("/a", "ok")
    await answerRead(readsOf("/a")[0], contextStatus({ key_context: size(42) }))
    expect(doberman().keyContexts["/a"]).toEqual(size(42))
    act(() => doberman().refreshContextStatus("/a"))
    await act(async () => { readsOf("/a")[1].answer.reject(new Error("closed")) })
    expect(doberman().keyContexts["/a"]).toEqual(size(42))
    expect(mock.log.some(line => line.startsWith("[doberman-context-status] failed gen=") && line.includes("detail=closed") && line.endsWith("project=/a"))).toBe(true)
  })
})

describe("重なりと遅れて届く応答（#237 AC-2・AC-3）", () => {
  it("続けて頼まれたら毎回起動し、予約しない。後から届いた古い応答は採らず、ログに残す", async () => {
    mount()
    act(() => { doberman().refreshContextStatus("/a"); doberman().refreshContextStatus("/a") })
    const [first, second] = readsOf("/a")
    expect(readsOf("/a")).toHaveLength(2)
    await answerRead(second, contextStatus({ key_context: size(300) }))
    await answerRead(first, contextStatus({ key_context: size(100) }))
    expect(doberman().keyContexts["/a"]).toEqual(size(300))
    await settle()
    expect(readsOf("/a")).toHaveLength(2) // 終わった後に取り直さない
    expect(mock.log.filter(line => line.startsWith("[doberman-context-status] stale gen=1 latest=2"))).toHaveLength(1)
  })

  it("議事録の生成は契機にしない（未反映の件数は画面で使わない）", async () => {
    mount()
    await settle()
    mock.results = { "/a": { version: 1 } }
    view.rerender()
    await settle()
    expect(readsOf("/a")).toHaveLength(0)
  })

  it("返事待ちの整理案は案件ごとに持ち、別案件の答えと混ざらない", async () => {
    mount()
    arrive("/a")
    await answerContext("/a", "ok", { waiting: [TIDY] })
    expect(doberman().tidyStatus["/a"]).toEqual(waitingTidy)
    arrive("/b")
    await answerContext("/b", "ok")
    await answerRead(readsOf("/a").at(-1)!, contextStatus({ waiting: [TIDY] }))
    expect(doberman().tidyStatus["/a"]).toEqual(waitingTidy)
    expect(doberman().tidyStatus["/b"]).toBeUndefined()
    // 返事をして台帳から外れたら、読み直しで消える
    act(() => doberman().refreshContextStatus("/a"))
    await answerRead(readsOf("/a").at(-1)!, contextStatus())
    expect(doberman().tidyStatus["/a"]).toBeUndefined()
  })

  it("判定の間に読み取りが始まったら、判定の台帳と字数は採らず、読み取りの答えを出す", async () => {
    mount()
    arrive("/a")
    act(() => doberman().refreshContextStatus("/a"))
    await answerContext("/a", "ok", { waiting: [TIDY], key_context: size(4000) })
    expect(doberman().tidyStatus["/a"]).toBeUndefined()
    expect(doberman().keyContexts["/a"]).toBeUndefined()
    await answerRead(readsOf("/a").at(-1)!, contextStatus({ key_context: size(4100), waiting: [TIDY] }))
    expect(doberman().tidyStatus["/a"]).toEqual(waitingTidy)
    expect(doberman().keyContexts["/a"]).toEqual(size(4100))
  })

  it("古くなった判定でも、整理の会話の開始（tidy_start）は続ける（台帳と字数だけを採らない）", async () => {
    mount()
    arrive("/a")
    act(() => doberman().refreshContextStatus("/a"))
    await answerContext("/a", "ok", { key_context: size(6000), tidy_start: { chat_key: "sk1-tidy", text: "整理の案を示してください" } })
    await settle()
    expect(doberman().keyContexts["/a"]).toBeUndefined()
    // 会話の起動はテストダブルで失敗させてある。起動を試みたことが記録に残る。
    expect(mock.log.some(line => line.includes("context_tidy_start_failed chat=sk1-tidy"))).toBe(true)
  })
})

describe("キーコンテクストの判定の契機（#249、Issue #312）", () => {
  const TIDY_START = { key_context: size(6000), tidy_start: { chat_key: "sk1-new", text: "整理の案を示してください" } }

  it("AC-6: 時期の答えが割り当てた整理の会話を起動できなければ、作れなかったと理由を残す（次の到達の判定は CLI が戻す）", async () => {
    mount()
    arrive("/a")
    await answerContext("/a", "ok", TIDY_START)
    await waitFor(() => expect(doberman().tidyStatus["/a"]).toEqual({ status: "failed" }))
    expect(mock.log).toEqual(expect.arrayContaining([
      "[doberman-auto-patrol] due due=false reason=not_yet check_id=- last=none context=none project=/a",
      "[doberman-auto-patrol] context status=none project=/a",
      "[doberman-auto-patrol] context_tidy_start_failed chat=sk1-new project=/a",
    ]))
  })

  it("AC-6: 判定の失敗は理由と一緒に残し、返事待ちの整理案を表示できなくしない", async () => {
    mount()
    arrive("/a")
    await answerContext("/a", "fail")
    expect(mock.log).toContain("[doberman-auto-patrol] context status=failed reason=OSError project=/a")
    await answerRead(readsOf("/a")[0], contextStatus({ waiting: [TIDY] }))
    expect(doberman().tidyStatus["/a"]).toEqual(waitingTidy)
  })

  it("Issue #312: 自動反映が要る答えは、会話を作らずに本体を 1 つ起動する", async () => {
    mount()
    arrive("/a")
    await answerContext("/a", "ok", { status: "due" })
    expect(mock.helpers.filter(name => name === "runDobermanAutoPatrol")).toHaveLength(1)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: false })
    expect(doberman().tidyStatus["/a"]).toBeUndefined()
    expect(mock.log.some(line => line.includes("context_tidy_start"))).toBe(false)
  })

  it("AC-3・AC-7・#257: 到達で起動した会話の生成中は今回の整備の途中なので、手動の整備を受け付けない", async () => {
    let release!: () => void
    mock.chatGate = new Promise(resolve => { release = resolve })
    mount()
    arrive("/a")
    await answerContext("/a", "ok", TIDY_START)
    expect(doberman().tidyStatus["/a"]).toEqual({ status: "checking" })
    act(() => doberman().startManualPatrol("/a"))
    expect(mock.helpers.filter(name => name === "runDobermanAutoPatrol")).toHaveLength(0)
    expect(mock.log).toContain("[doberman-auto-patrol] manual skipped=busy reason=running project=/a")
    await act(async () => { release() })
    await settle()
    expect(mock.helpers.filter(name => name === "runDobermanAutoPatrol")).toHaveLength(0) // 断った整備を後から起動しない
  })
})
