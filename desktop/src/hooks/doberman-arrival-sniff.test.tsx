// @vitest-environment jsdom
// 到達による数え直し（#224）: 時期の問い合わせ（`patrol --due`）が recently_checked と答えた到達では、開いたときの判定の
// 後の数え直し（sniff）を頼まない。判定は答えを待たずに進み、判定が数えた字数を案件ごとに出す。
// 本物の WorkspaceFocusProvider と DobermanChatProvider に載せ、CLI の helper と applog だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useDobermanChat, type DobermanChatContextType } from "@/hooks/useDobermanChat"
import { useWorkspaceFocus, type WorkspaceFocusContextType } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import type { DobermanKeyContextSize, DobermanMinutesStatus, DobermanProposalStart } from "@/lib/doberman"

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void; reject: (error: unknown) => void }

const mock = vi.hoisted(() => ({
  due: [] as { projectDir: string; answer: Deferred<{ due: boolean; reason: string }> }[],
  proposals: [] as { projectDir: string; answer: Deferred<DobermanProposalStart> }[],
  sniffs: [] as { projectDir: string; answer: Deferred<DobermanMinutesStatus> }[],
  log: [] as string[],
  results: {} as Record<string, { version: number }>,
}))
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => [] }))
vi.mock("@/hooks/useListenSession", () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock("@/hooks/useMinutesJob", () => ({ useMinutesJob: () => ({ results: mock.results }) }))
vi.mock("@/lib/doberman-jobs", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman-jobs")>(),
  startDobermanChat: async () => { throw new Error("chat did not start") },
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
  return {
    ...original,
    runDobermanPatrolDue: ({ projectDir }: { projectDir: string }) => {
      const answer = later<{ due: boolean; reason: string }>()
      mock.due.push({ projectDir, answer })
      return answer.promise
    },
    runDobermanContextProposalStart: ({ projectDir }: { projectDir: string }) => {
      const answer = later<DobermanProposalStart>()
      mock.proposals.push({ projectDir, answer })
      return answer.promise
    },
    runDobermanSniff: ({ projectDir }: { projectDir: string }) => {
      const answer = later<DobermanMinutesStatus>()
      mock.sniffs.push({ projectDir, answer })
      return answer.promise
    },
    runDobermanListChats: async () => ({ conversations: [], invalid: [] }),
    runDobermanAutoPatrol: () => ({ cancel: () => {} }),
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
const sniffsOf = (projectDir: string) => mock.sniffs.filter(row => row.projectDir === projectDir).length
const sniffLines = (projectDir: string) => mock.log.filter(line => line.startsWith("[doberman-sniff]") && line.endsWith(`project=${projectDir}`))
const answerDue = (projectDir: string, reason: string) => act(async () => { lastOf(mock.due, projectDir).answer.resolve({ due: false, reason }) })
const answerProposal = (projectDir: string, outcome: "ok" | "fail", keyContext?: DobermanKeyContextSize) => act(async () => {
  const { answer } = lastOf(mock.proposals, projectDir)
  if (outcome === "ok") answer.resolve({ status: "no_proposal", waiting: [], ...(keyContext && { key_context: keyContext }) })
  else answer.reject(new Error("start failed"))
})

/** A に着いて変更なし（not_yet）と答え、判定と数え直しを終えてから B へ移る。数え直しは閉じずに残す（open）こともできる。 */
async function visitAThenB({ leaveSniffOpen = false } = {}) {
  arrive("/a")
  await answerDue("/a", "not_yet")
  await answerProposal("/a", "ok")
  await waitFor(() => expect(sniffsOf("/a")).toBe(1))
  if (!leaveSniffOpen) await act(async () => { mock.sniffs[0].answer.resolve({ unreviewed: [] }) })
  arrive("/b")
  await answerDue("/b", "not_yet")
  await answerProposal("/b", "ok")
}

beforeEach(() => {
  mock.due = []
  mock.proposals = []
  mock.sniffs = []
  mock.log = []
  mock.results = {}
})
afterEach(cleanup)

describe("到達による数え直し（#224）", () => {
  const orders = [
    { name: "判定の答えが先", dueFirst: true },
    { name: "時期の答えが先", dueFirst: false },
  ]
  const outcomes = ["ok", "fail"] as const
  for (const { name, dueFirst } of orders) {
    for (const outcome of outcomes) {
      it(`AC-1: A → B → A で A が recently_checked なら、A の数え直しを起動も予約もしない（${name}・判定 ${outcome}）`, async () => {
        mount()
        await visitAThenB({ leaveSniffOpen: true })
        const before = sniffLines("/a").length
        arrive("/a")
        // 判定は時期の答えを待たずに始まる。
        expect(mock.proposals.filter(row => row.projectDir === "/a")).toHaveLength(2)
        if (dueFirst) { await answerProposal("/a", outcome); await answerDue("/a", "recently_checked") }
        else { await answerDue("/a", "recently_checked"); await answerProposal("/a", outcome) }
        await settle()
        // 最初の到達の数え直しが終わっても、取り直し（rerun）は出ない。
        await act(async () => { mock.sniffs[0].answer.resolve({ unreviewed: [] }) })
        await settle()
        expect(sniffsOf("/a")).toBe(1)
        expect(sniffLines("/a").slice(before).filter(line => / (started|coalesced|rerun) /.test(line))).toEqual([])
        expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=recently_checked checked_at=- last=none project=/a")
        expect(mock.log).toContain("[doberman-auto-patrol] arrival_sniff skipped=recently_checked project=/a")
      })
    }
  }

  for (const [reason, expected] of [["recently_checked", 0], ["not_yet", 1]] as const) {
    it(`判定は成功し続く更新案の会話の起動に失敗しても、到達による数え直しは ${reason} で ${expected} 回だけ頼み、取り直しを予約しない`, async () => {
      mount()
      arrive("/a")
      await act(async () => { lastOf(mock.proposals, "/a").answer.resolve({ status: "checking", chat_key: "ck1", title: "t", waiting: [] }) })
      await answerDue("/a", reason)
      await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] context_proposal_start_failed detail=proposal turn did not start project=/a"))
      await settle()
      expect(doberman().proposalStatus["/a"]?.status).toBe("failed")
      expect(sniffsOf("/a")).toBe(expected)
      expect(sniffLines("/a").filter(line => / (coalesced|rerun) /.test(line))).toEqual([])
    })
  }

  it("AC-2・AC-3: 前回の件数が無い案件でも recently_checked なら数えず、件数は未取得のまま、判定が数えた字数を出す", async () => {
    mount()
    arrive("/a")
    await answerProposal("/a", "ok", size(1200))
    await answerDue("/a", "recently_checked")
    await settle()
    expect(sniffsOf("/a")).toBe(0)
    expect(doberman().minutes["/a"]).toBeUndefined()
    expect(doberman().keyContexts["/a"]).toEqual(size(1200))
  })

  it("AC-3: 別の案件の判定が遅れて届いても、その案件の字数として持ち、今の案件の字数を上書きしない", async () => {
    mount()
    arrive("/a")
    arrive("/b")
    await answerProposal("/b", "ok", size(200))
    await answerProposal("/a", "ok", size(4500))
    expect(doberman().keyContexts["/b"]).toEqual(size(200))
    expect(doberman().keyContexts["/a"]).toEqual(size(4500))
  })

  it("AC-3: 数え直しの字数と判定の字数は、後に届いた方を出す", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", "not_yet")
    await answerProposal("/a", "ok", size(100))
    await waitFor(() => expect(sniffsOf("/a")).toBe(1))
    expect(doberman().keyContexts["/a"]).toEqual(size(100))
    await act(async () => { mock.sniffs[0].answer.resolve({ unreviewed: [], key_context: size(300) }) })
    expect(doberman().keyContexts["/a"]).toEqual(size(300))
  })

  for (const [name, answer] of [
    ["初回・60 分経過後（first・changed・not_yet）", (dir: string) => answerDue(dir, "not_yet")],
    ["時期の判定に失敗", (dir: string) => act(async () => { lastOf(mock.due, dir).answer.reject(new Error("closed")) })],
  ] as const) {
    it(`AC-4: ${name}の到達では従来どおり判定の後に数え直す`, async () => {
      mount()
      arrive("/a")
      await answerProposal("/a", "ok")
      expect(sniffsOf("/a")).toBe(0) // 時期の答えを待つ
      await answer("/a")
      await waitFor(() => expect(sniffsOf("/a")).toBe(1))
    })
  }

  it("AC-4: 時期を尋ねなかった（整備中）到達では従来どおり数え直す", async () => {
    mount()
    act(() => doberman().startPatrol("/a", "minutes"))
    arrive("/a")
    expect(mock.due).toHaveLength(0)
    await answerProposal("/a", "ok")
    await waitFor(() => expect(sniffsOf("/a")).toBe(1))
  })

  it("AC-4: recently_checked の案件でも、提案の見送り・案件にいる間の数え直しの依頼は動き、時間だけでは起動しない", async () => {
    vi.useFakeTimers({ toFake: ["Date"] })
    try {
      mount()
      arrive("/a")
      await answerDue("/a", "recently_checked")
      await answerProposal("/a", "ok")
      await settle()
      expect(sniffsOf("/a")).toBe(0)
      vi.setSystemTime(Date.now() + 61 * 60 * 1000)
      await settle()
      expect(sniffsOf("/a")).toBe(0) // 滞在中に 60 分たっただけでは起動しない
      act(() => doberman().refreshMinutes("/a")) // 整備の終了・保存・会話の終了などが頼む経路
      expect(sniffsOf("/a")).toBe(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it("AC-6: 到達で数え直しを省いた前回件数の無い案件でも、最初の議事録ができたら数え直す。最初に見えていた結果では数えない", async () => {
    mock.results = { "/old": { version: 1 } }
    mount()
    await settle()
    expect(sniffsOf("/old")).toBe(0) // provider ができる前からある結果は、生成の完了ではない
    arrive("/a")
    await answerDue("/a", "recently_checked")
    await answerProposal("/a", "ok")
    await settle()
    expect(sniffsOf("/a")).toBe(0)
    mock.results = { ...mock.results, "/a": { version: 1 } }
    view.rerender()
    await waitFor(() => expect(sniffsOf("/a")).toBe(1))
    expect(sniffsOf("/old")).toBe(0)
  })
})
