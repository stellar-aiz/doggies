// @vitest-environment jsdom
// 1 回の整備（#257）: 自動は到達時の時期の問い合わせから、手動は「今すぐ整備する」から、今回の本体・提案の判定・裏で
// 起動した更新案と整理の会話の最初のターンがすべて終わるまでを 1 つの整備として扱い、重複の防止・完了・停止に共用する。
// 本物の WorkspaceFocusProvider と DobermanChatProvider に載せ、CLI の helper・会話の transport・applog だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, screen, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useDobermanChat, type DobermanChatContextType } from "@/hooks/useDobermanChat"
import { DobermanSniffSection } from "@/components/ai-agent/doberman-sniff-section"
import { useWorkspaceFocus, type WorkspaceFocusContextType } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { dobermanPatrolAllResult, type DobermanPatrolAllResult, type DobermanPatrolDue, type DobermanPatrolRun, type DobermanProposalStart } from "@/lib/doberman"
import type { DobermanJob, DobermanTurn } from "@/lib/doberman-jobs"

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void; reject: (error: unknown) => void }
type Body = { projectDir: string; manual?: boolean; onResult: (result: DobermanPatrolAllResult) => void; onClose: () => void; onError: (e: unknown) => void; cancel: ReturnType<typeof vi.fn> }
const mock = vi.hoisted(() => ({
  due: [] as { projectDir: string; answer: Deferred<DobermanPatrolDue> }[],
  proposals: [] as { projectDir: string; trigger?: string; answer: Deferred<DobermanProposalStart> }[],
  bodies: [] as Body[],
  stopped: [] as string[],
  log: [] as string[],
  /** Rust が持つ会話の snapshot。poll（listDobermanJobs）がこれを返す。 */
  jobs: {} as Record<string, DobermanJob>,
  starts: [] as string[],
  sends: [] as string[],
  stops: [] as string[],
  /** 鍵ごとに会話の起動を止める・失敗させる。 */
  startGates: {} as Record<string, Promise<void>>,
  startFails: new Set<string>(),
}))
const later = <T,>(): Deferred<T> => {
  let resolve!: (value: T) => void
  let reject!: (error: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}
const jobOf = (projectDir: string, chatKey: string, revision: number, turns: DobermanTurn[]): DobermanJob => ({
  jobId: `${projectDir}::${chatKey}`, projectDir, chatKey, generation: 1, revision, connection: "ready", canSend: true, ended: false, turns,
})
const turnOf = (status: DobermanTurn["status"], result?: DobermanTurn["result"]): DobermanTurn => ({
  turnKey: "t1", prompt: "p", text: "", startedAt: 1, receivedAt: 1, sent: true, status, stopRequested: false, result,
})
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => [] }))
vi.mock("@/hooks/useListenSession", () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock("@/hooks/useMinutesJob", () => ({ useMinutesJob: () => ({ results: {} }) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: async (line: string) => { mock.log.push(line) } }))
vi.mock("@/lib/doberman-jobs", async (importOriginal) => {
  const sent = (job: DobermanJob) => {
    mock.sends.push(job.chatKey)
    const next = jobOf(job.projectDir, job.chatKey, 2, [turnOf("streaming")])
    mock.jobs[job.chatKey] = next
    return next
  }
  return {
    ...await importOriginal<typeof import("@/lib/doberman-jobs")>(),
    startDobermanChat: async (projectDir: string, chatKey: string) => {
      mock.starts.push(chatKey)
      if (chatKey in mock.startGates) await mock.startGates[chatKey]
      if (mock.startFails.has(chatKey)) throw new Error("chat did not start")
      return jobOf(projectDir, chatKey, 1, [])
    },
    sendDobermanPrompt: async (job: DobermanJob) => sent(job),
    sendDobermanContextProposal: async (job: DobermanJob) => sent(job),
    listDobermanJobs: async () => Object.values(mock.jobs),
    stopDobermanTurn: async (job: DobermanJob) => { mock.stops.push(job.chatKey) },
    closeDobermanChat: async () => {},
  }
})
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  runDobermanPatrolDue: ({ projectDir }: { projectDir: string }) => {
    const answer = later<DobermanPatrolDue>()
    mock.due.push({ projectDir, answer })
    return answer.promise
  },
  runDobermanContextProposalStart: ({ projectDir, trigger }: { projectDir: string; trigger?: string }) => {
    const answer = later<DobermanProposalStart>()
    mock.proposals.push({ projectDir, trigger, answer })
    return answer.promise
  },
  runDobermanOverview: async () => ({ indexes: [], targets: {}, key_context: { files: {}, total: 0, limit: 5000, over: false, unreadable: [] }, waiting: [] }),
  runDobermanListChats: async () => ({ conversations: [], invalid: [] }),
  runDobermanAutoPatrol: (options: Omit<Body, "cancel">) => {
    const cancel = vi.fn()
    mock.bodies.push({ ...options, cancel })
    return { cancel }
  },
  runDobermanPatrolStopped: async ({ projectDir }: { projectDir: string }) => { mock.stopped.push(projectDir); return true },
}))

const wrapper = ({ children }: { children: ReactNode }) =>
  <WorkspaceFocusProvider><DobermanChatProvider>{children}</DobermanChatProvider></WorkspaceFocusProvider>
let view: { result: { current: { focus: WorkspaceFocusContextType; doberman: DobermanChatContextType } } }
const mount = () => { view = renderHook(() => ({ focus: useWorkspaceFocus(), doberman: useDobermanChat() }), { wrapper }) }
const doberman = () => view.result.current.doberman
const arrive = (path: string) => act(() => view.result.current.focus.selectProject(path))
const settle = () => act(async () => { for (let i = 0; i < 10; i++) await Promise.resolve() })
const lastOf = <T extends { projectDir: string }>(list: T[], projectDir: string) => list.filter(row => row.projectDir === projectDir).at(-1)!

const PROPOSAL: DobermanProposalStart = { status: "checking", chat_key: "sk1-proposal", title: "キーコンテクストの更新案", waiting: [] }
const TIDY = { chat_key: "sk1-tidy", text: "整理して" }
const answerDue = async (projectDir: string, due: boolean, proposal?: DobermanProposalStart) => {
  await waitFor(() => expect(mock.due.some(row => row.projectDir === projectDir)).toBe(true))
  await act(async () => { lastOf(mock.due, projectDir).answer.resolve({ due, reason: due ? "changed" : "not_yet", last: null, ...(proposal && { proposal }) }) })
}
const answerCheck = (projectDir: string, proposal: DobermanProposalStart) =>
  act(async () => { lastOf(mock.proposals, projectDir).answer.resolve(proposal) })
const finishBody = (projectDir: string) => act(async () => {
  const body = lastOf(mock.bodies, projectDir)
  body.onResult(dobermanPatrolAllResult({ outcome: "done", run_id: `run-${mock.bodies.indexOf(body)}`, targets: {} }))
  body.onClose()
})
/** 生成中になった（送った snapshot を取り込んだ）のを待つ。 */
const generating = (chatKey: string) => waitFor(() => expect(doberman().jobs[chatKey]?.turns.at(-1)?.status).toBe("streaming"))
/** 会話の最初のターンを終える。poll が取り込むまで待つ。 */
const finishChat = async (chatKey: string, status: DobermanTurn["status"] = "completed", outcome: "published" | "no_change" | "failed" | "busy" = "no_change") => {
  const job = mock.jobs[chatKey]
  mock.jobs[chatKey] = jobOf(job.projectDir, chatKey, job.revision + 1, [turnOf(status, { proposal_outcome: outcome })])
  await waitFor(() => expect(doberman().jobs[chatKey]?.turns.at(-1)?.status).toBe(status))
}
const runFinished = (projectDir: string) => mock.log.filter(line => line.startsWith("[doberman-auto-patrol] run_finished ") && line.endsWith(`project=${projectDir}`))

beforeEach(() => {
  mock.due = []
  mock.proposals = []
  mock.bodies = []
  mock.stopped = []
  mock.log = []
  mock.jobs = {}
  mock.starts = []
  mock.sends = []
  mock.stops = []
  mock.startGates = {}
  mock.startFails = new Set()
})
afterEach(cleanup)

describe("整備の完了（#257 AC-1）", () => {
  it.each([
    ["本体 → 更新案 → 整理", ["body", "sk1-proposal", "sk1-tidy"]],
    ["整理 → 更新案 → 本体", ["sk1-tidy", "sk1-proposal", "body"]],
    ["更新案 → 本体 → 整理", ["sk1-proposal", "body", "sk1-tidy"]],
  ])("自動: %s の順に終わっても、最後の処理が終わるまで整備中のまま", async (_name, order) => {
    mount()
    arrive("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined() // 問い合わせだけの間は出さない
    await answerDue("/a", true, { ...PROPOSAL, tidy_start: TIDY })
    await generating("sk1-proposal")
    await generating("sk1-tidy")
    for (const [index, step] of order.entries()) {
      expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: false })
      if (step === "body") await finishBody("/a")
      else await finishChat(step)
      if (index < order.length - 1) expect(runFinished("/a")).toEqual([])
    }
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=body,chat:sk1-tidy,chat:sk1-proposal project=/a"])
  })

  it("手動: 本体と判定の後に起動した更新案が終わるまで整備中で、終わると次の手動を受け付ける", async () => {
    mount()
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
    await answerCheck("/a", PROPOSAL)
    await generating("sk1-proposal")
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
    await finishChat("sk1-proposal", "completed", "published")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=manual outcome=done tasks=body,check,chat:sk1-proposal project=/a"])
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
  })

  it("本体なしで提案のみ: 時期でなくても判定が起動した会話が終わるまで整備中", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, PROPOSAL)
    await generating("sk1-proposal")
    expect(mock.bodies).toHaveLength(0)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    await finishChat("sk1-proposal")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=chat:sk1-proposal project=/a"])
  })

  it("提案なし: 本体の終わりで終わる。対象なし: 問い合わせの答えで終わり、整備中を出さない（idle と failed を区別する）", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", true)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    arrive("/b")
    await answerDue("/b", false, { status: "no_proposal", waiting: [] })
    expect(doberman().autoPatrols["/b"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=body project=/a"])
    expect(runFinished("/b")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=idle tasks=- project=/b"])
  })
})

describe("重ねない（#257 AC-2）", () => {
  it("自動の問い合わせ中は手動を断り、理由と再操作できる時点を返す。終わった後は受け付ける", async () => {
    mount()
    arrive("/a")
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: false, reason: "checking", retry: "after_finish" })
    expect(doberman().lastPatrols["/a"]?.checking).toBe(true)
    expect(mock.bodies).toHaveLength(0)
    expect(mock.log).toContain("[doberman-auto-patrol] manual skipped=busy reason=checking project=/a")
    await answerDue("/a", false)
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
    expect(doberman().lastPatrols["/a"]?.checking).toBeUndefined()
    expect(mock.bodies.map(body => body.manual)).toEqual([true])
  })

  it("整備中の再訪・連打で二重起動しない。理由は running。別の案件は独立する", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, PROPOSAL)
    await generating("sk1-proposal")
    arrive("/b")
    arrive("/a")
    await settle()
    expect(mock.due.map(row => row.projectDir)).toEqual(["/a", "/b"])
    expect(mock.log).toContain("[doberman-auto-patrol] arrived skipped=busy project=/a")
    let started: unknown
    act(() => { doberman().startManualPatrol("/a"); started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: false, reason: "running", retry: "after_finish" })
    expect(mock.bodies).toHaveLength(0)
    expect(mock.proposals).toHaveLength(0)
    // /b は /a の整備に関係なく手動を受け付ける（/b は問い合わせ中なので、答えの後）
    await answerDue("/b", false)
    act(() => { started = doberman().startManualPatrol("/b") })
    expect(started).toEqual({ accepted: true })
  })

  it("古い知らせが新しい整備を消さない（前回の本体の終わりが重ねて届いても、今回は整備中のまま）", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    await answerCheck("/a", { status: "no_proposal", waiting: [] })
    const first = mock.bodies[0]
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    act(() => { doberman().startManualPatrol("/a") })
    await act(async () => { first.onClose(); first.onError(new Error("late")) })
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
    expect(runFinished("/a")).toHaveLength(1)
  })
})

describe("失敗しても残りを追う（#257 AC-3）", () => {
  it("本体の失敗・判定の失敗の後も起動した会話を追い、全部が終わったら失敗として終える", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    act(() => lastOf(mock.bodies, "/a").onError(new Error("spawn failed")))
    await waitFor(() => expect(doberman().lastPatrols["/a"]).toEqual({ ended: { startedAt: expect.any(Number) as number, status: "failed", error: "spawn failed" } }))
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    await act(async () => { lastOf(mock.proposals, "/a").answer.reject(new Error("closed")) })
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=manual outcome=failed tasks=body,check failed=body,check project=/a"])
  })

  it("会話の起動拒否と生成途中の失敗は、その処理の終わりとして残りを追い、終わった後は整備中にも成功にもならない", async () => {
    mock.startFails.add("sk1-tidy")
    mount()
    arrive("/a")
    await answerDue("/a", false, { ...PROPOSAL, tidy_start: TIDY })
    await generating("sk1-proposal")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] context_tidy_start_failed chat=sk1-tidy project=/a"))
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    await finishChat("sk1-proposal", "failed", "failed")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(doberman().proposalStatus["/a"]?.status).toBe("failed")
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=failed tasks=chat:sk1-tidy,chat:sk1-proposal failed=chat:sk1-tidy,chat:sk1-proposal project=/a"])
  })

  it("問い合わせの失敗も失敗として終える", async () => {
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.due).toHaveLength(1))
    await act(async () => { mock.due[0].answer.reject(new Error("closed")) })
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=failed tasks=- failed=due project=/a"])
  })
})

describe("提案のロックを取れず始まらなかった生成は未実施として終える（#259 AC-5）", () => {
  it("自動・残処理あり: 本体が終わるまで整備中で、未実施は成功にも失敗にも数えず、再実行も下書きもない", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", true, PROPOSAL)
    await generating("sk1-proposal")
    await finishChat("sk1-proposal", "not_sent", "busy")
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    expect(runFinished("/a")).toEqual([])
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=not_started tasks=body,chat:sk1-proposal not_started=chat:sk1-proposal project=/a"])
    expect(mock.log).toContain("[doberman-auto-patrol] context_proposal_start not_started=busy chat=sk1-proposal project=/a")
    await settle()
    expect(mock.starts).toEqual(["sk1-proposal"]) // 解除後の自動の再実行はしない
    expect(mock.sends).toEqual(["sk1-proposal"])
    expect(doberman().drafts["sk1-proposal"]).toBeUndefined() // 生成の依頼文を下書きに戻さない
    expect(doberman().proposalStatus["/a"]?.status).toBe("not_started") // 失敗とも案なしとも出さない
  })

  it("手動・残処理なし: 最後の生成が始まらずに終わったら整備中が解け、次の手動を受け付ける", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    await finishBody("/a")
    await answerCheck("/a", PROPOSAL)
    await generating("sk1-proposal")
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
    await finishChat("sk1-proposal", "not_sent", "busy")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=manual outcome=not_started tasks=body,check,chat:sk1-proposal not_started=chat:sk1-proposal project=/a"])
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
  })

  it("別の処理の失敗は失敗のまま残し、未実施と並べて記録する", async () => {
    mock.startFails.add("sk1-tidy")
    mount()
    arrive("/a")
    await answerDue("/a", false, { ...PROPOSAL, tidy_start: TIDY })
    await generating("sk1-proposal")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] context_tidy_start_failed chat=sk1-tidy project=/a"))
    await finishChat("sk1-proposal", "not_sent", "busy")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=failed tasks=chat:sk1-tidy,chat:sk1-proposal failed=chat:sk1-tidy not_started=chat:sk1-proposal project=/a"])
  })
})

describe("一度の停止で今回の整備を止める（#257 AC-5・AC-6）", () => {
  it("照会中に止めると、答えの後に本体も会話も起動せず、本体の記録・当日停止を変えない", async () => {
    mount()
    arrive("/a")
    act(() => doberman().stopAutoPatrol("/a"))
    await answerDue("/a", true, { ...PROPOSAL, tidy_start: TIDY })
    await settle()
    expect(mock.bodies).toHaveLength(0)
    expect(mock.starts).toEqual([])
    expect(mock.stopped).toEqual([])
    expect(doberman().lastPatrols["/a"]).toEqual({ run: null })
    expect([doberman().proposalStatus["/a"]?.status, doberman().tidyStatus["/a"]?.status]).toEqual(["stopped", "stopped"])
    expect(mock.log).toEqual(expect.arrayContaining([
      "[doberman-auto-patrol] due skipped=stopped project=/a",
      "[doberman-auto-patrol] context_tidy_start skipped=stopped chat=sk1-tidy project=/a",
      "[doberman-auto-patrol] context_proposal_start skipped=stopped chat=sk1-proposal project=/a",
      "[doberman-auto-patrol] run_finished trigger=auto outcome=stopped tasks=- project=/a",
    ]))
  })

  it("判定中に止めると、本体を落として記録を頼み、判定の答えを待って会話を起動しない（手動は今回限りの停止）", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    act(() => doberman().stopAutoPatrol("/a"))
    expect(mock.bodies[0].cancel).toHaveBeenCalledTimes(1)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping", manual: true })
    await act(async () => { mock.bodies[0].onClose() })
    await waitFor(() => expect(mock.stopped).toEqual(["/a"]))
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping" }) // 停止要求だけでは終えない
    await answerCheck("/a", PROPOSAL)
    await settle()
    expect(mock.starts).toEqual([])
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=manual outcome=stopped tasks=body,check project=/a"])
  })

  it("会話の起動中に止めると、送らずに終える", async () => {
    const gate = later<void>()
    mock.startGates["sk1-proposal"] = gate.promise
    mount()
    arrive("/a")
    await answerDue("/a", false, PROPOSAL)
    await waitFor(() => expect(mock.starts).toEqual(["sk1-proposal"]))
    act(() => doberman().stopAutoPatrol("/a"))
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping" })
    await act(async () => { gate.resolve() })
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    expect(mock.sends).toEqual([])
    expect(runFinished("/a")[0]).toContain("outcome=stopped")
  })

  it("生成中・本体終了後に止めると、今回の会話だけを止め、終わったと確かめるまで追う。本体の記録と当日停止は変えない", async () => {
    mount()
    // 同じ案件の通常の会話（整備に属さない）
    mock.jobs["sk1-user"] = jobOf("/a", "sk1-user", 2, [turnOf("streaming")])
    await waitFor(() => expect(doberman().jobs["sk1-user"]).toBeDefined())
    arrive("/a")
    await answerDue("/a", true, PROPOSAL)
    await generating("sk1-proposal")
    await finishBody("/a")
    const last = doberman().lastPatrols["/a"]
    expect(last?.run?.run_id).toBe("run-0")
    act(() => doberman().stopAutoPatrol("/a"))
    await waitFor(() => expect(mock.stops).toEqual(["sk1-proposal"]))
    expect(mock.stopped).toEqual([])
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping" })
    await finishChat("sk1-proposal", "stopped", "failed")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(doberman().lastPatrols["/a"]).toEqual(last) // 完成済みの成果は残す
    expect(doberman().proposalStatus["/a"]?.status).toBe("stopped")
    expect(mock.stops).toEqual(["sk1-proposal"]) // 通常の会話は止めない
    expect(doberman().jobs["sk1-user"]?.turns.at(-1)?.status).toBe("streaming") // 終わりを待たない
    expect(runFinished("/a")[0]).toContain("outcome=stopped")
  })

  it("自動の本体の停止は記録を頼む（当日停止にするかは CLI が台帳の trigger で決める）", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", true)
    act(() => doberman().stopAutoPatrol("/a"))
    await act(async () => { mock.bodies[0].onClose() })
    await waitFor(() => expect(mock.stopped).toEqual(["/a"]))
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.ended).toMatchObject({ status: "stopped", recorded: true }))
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
  })

  it("返信後の判定と整理は整備に含めず、整備の完了を妨げない", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false)
    // 返事で更新案が終わった → 提案の判定を 1 回（整備の外、#258）。新しい議事録は無く、整理を割り当てた
    mock.jobs["sk1-reply"] = jobOf("/a", "sk1-reply", 2, [{ ...turnOf("completed", { proposal_outcome: "applied" }), turnKey: "t-reply" }])
    await waitFor(() => expect(mock.proposals.some(row => row.trigger === "reply")).toBe(true))
    await answerCheck("/a", { status: "no_proposal", waiting: [], tidy_start: TIDY })
    await generating("sk1-tidy")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
    // 生成中の整理があるので、手動の整備は本体だけを進め、提案を判定しない（#249 AC-7）
    expect(mock.proposals.filter(row => row.trigger !== "reply")).toEqual([])
    expect(mock.log).toContain("[doberman-auto-patrol] context_proposal trigger=manual skipped=running project=/a")
    act(() => doberman().stopAutoPatrol("/a"))
    await settle()
    expect(mock.stops).toEqual([]) // 整備の停止は返信後の整理を止めない
  })
})

// 主表示は本体・更新案・整理案の 3 つの終わり方で決める（#260）。整備欄を同じ provider に載せて確かめる。
describe("整備全体が成功していなければ整備済みと出さない（#260）", () => {
  const NOT_STARTED = /更新案の作成を始められませんでした/
  const FAILED = /整理の案を作成できませんでした/
  const NO_PROPOSAL: DobermanProposalStart = { status: "no_proposal", waiting: [] }
  const mountCard = () => {
    view = renderHook(() => ({ focus: useWorkspaceFocus(), doberman: useDobermanChat() }), { wrapper: ({ children }: { children: ReactNode }) =>
      <WorkspaceFocusProvider><DobermanChatProvider>{children}<DobermanSniffSection projectDir="/a" /></DobermanChatProvider></WorkspaceFocusProvider> })
  }
  const RECORD = { run_id: "r", outcome: "done" as const, targets: { work: { state: "done" as const } } }
  const bodyDone = () => act(async () => {
    const body = lastOf(mock.bodies, "/a")
    body.onResult(dobermanPatrolAllResult(RECORD))
    body.onClose()
  })
  const manual = () => act(() => { doberman().startManualPatrol("/a") })
  const maintained = () => screen.queryByText("整備済み") !== null
  const noProposal = () => screen.queryByText("更新提案はありません") !== null
  const arriveAgain = async (proposal?: DobermanProposalStart, last: DobermanPatrolRun = RECORD) => {
    const asked = mock.due.filter(row => row.projectDir === "/a").length
    arrive("/b")
    arrive("/a")
    await waitFor(() => expect(mock.due.filter(row => row.projectDir === "/a")).toHaveLength(asked + 1))
    await act(async () => { lastOf(mock.due, "/a").answer.resolve({ due: false, reason: "not_yet", last, ...(proposal && { proposal }) }) })
    await settle()
  }
  const busyRun = async () => {
    mountCard()
    manual()
    await bodyDone()
    await answerCheck("/a", PROPOSAL)
    await generating("sk1-proposal")
    await finishChat("sk1-proposal", "not_sent", "busy")
    await settle()
  }

  it("全部が終わって案が無ければ整備済みで、更新提案はありませんとは重ねて言わない", async () => {
    mountCard()
    manual()
    await bodyDone()
    await answerCheck("/a", NO_PROPOSAL)
    await waitFor(() => expect(maintained()).toBe(true))
    expect(noProposal()).toBe(false)
  })

  it("更新案がロックの競合で未開始なら未実施と案内する。判定を省いた開き直しでは戻らず、判定し直せば戻る", async () => {
    await busyRun()
    expect([maintained(), noProposal()]).toEqual([false, false])
    expect(screen.getByText(NOT_STARTED)).toBeTruthy()
    await arriveAgain()
    expect(maintained()).toBe(false)
    expect(screen.getByText(NOT_STARTED)).toBeTruthy()
    await arriveAgain(NO_PROPOSAL)
    expect(maintained()).toBe(true)
    expect(screen.queryByText(NOT_STARTED)).toBeNull()
  })

  it("未実施の後に手動で整備し直して成功すれば整備済みになる", async () => {
    await busyRun()
    manual()
    await bodyDone()
    await answerCheck("/a", NO_PROPOSAL)
    await waitFor(() => expect(maintained()).toBe(true))
  })

  it("本体の成功後に整理案の生成が失敗したら、整理案を作れなかったと案内する", async () => {
    mountCard()
    manual()
    await bodyDone()
    await answerCheck("/a", { ...NO_PROPOSAL, tidy_start: TIDY })
    await generating("sk1-tidy")
    await finishChat("sk1-tidy", "failed")
    await settle()
    expect([maintained(), noProposal()]).toEqual([false, false])
    expect(screen.getByText(FAILED)).toBeTruthy()
  })

  it.each([["整理案", { ...NO_PROPOSAL, tidy_start: TIDY }, "sk1-tidy", /整理の案の作成を停止しました/], ["更新案", PROPOSAL, "sk1-proposal", /更新案の処理を停止しました/]] as const)(
    "本体の成功後に残った%sの処理を止めたら、中断と案内する", async (_name, answer, chatKey, text) => {
      mountCard()
      manual()
      await bodyDone()
      await answerCheck("/a", answer)
      await generating(chatKey)
      act(() => doberman().stopAutoPatrol("/a"))
      await finishChat(chatKey, "stopped", "failed")
      await settle()
      expect([maintained(), noProposal()]).toEqual([false, false])
      expect(screen.getByText(text)).toBeTruthy()
    })

  it.each([["整備の後", false], ["次の手動の整備の途中", true]] as const)(
    "案への回答の後の整理案が%sに失敗しても、整備済みと出さない", async (_name, duringManual) => {
      mountCard()
      arrive("/a")
      await act(async () => { lastOf(mock.due, "/a").answer.resolve({ due: false, reason: "not_yet", last: RECORD, proposal: NO_PROPOSAL }) })
      await waitFor(() => expect(maintained()).toBe(true))
      mock.jobs["sk1-reply"] = jobOf("/a", "sk1-reply", 2, [{ ...turnOf("completed", { proposal_outcome: "applied" }), turnKey: "t-reply" }])
      await waitFor(() => expect(mock.proposals.some(row => row.trigger === "reply")).toBe(true))
      await answerCheck("/a", { ...NO_PROPOSAL, tidy_start: TIDY })
      await generating("sk1-tidy")
      if (duringManual) manual()
      await finishChat("sk1-tidy", "failed")
      if (duringManual) await bodyDone()
      await settle()
      expect(maintained()).toBe(false)
      expect(screen.getByText(FAILED)).toBeTruthy()
    })

  it("本体が記録を残さず失敗したら、開き直して案なしと判定されても、前回の成功から整備済みに戻さない", async () => {
    mountCard()
    manual()
    act(() => lastOf(mock.bodies, "/a").onError(new Error("spawn failed")))
    await answerCheck("/a", NO_PROPOSAL)
    await settle()
    expect(screen.getByText(/整備が完了しませんでした（spawn failed）/)).toBeTruthy()
    await arriveAgain(NO_PROPOSAL)
    expect([maintained(), noProposal()]).toEqual([false, false])
    expect(screen.getByText(/整備が完了しませんでした（spawn failed）/)).toBeTruthy()
    // 別の画面・CLI の後の整備が成功していれば、その記録に替わる
    await arriveAgain(NO_PROPOSAL, { ...RECORD, run_id: "later", started_at: new Date(Date.now() + 60_000).toISOString() })
    expect(maintained()).toBe(true)
  })

  it("判定の途中で止めたら、作る案が無くても整備済みと出さない", async () => {
    mountCard()
    manual()
    await bodyDone()
    act(() => doberman().stopAutoPatrol("/a"))
    await answerCheck("/a", NO_PROPOSAL)
    await settle()
    expect([maintained(), noProposal()]).toEqual([false, false])
    expect(screen.getByText(/更新案の処理を停止しました/)).toBeTruthy()
  })

  it("止めた本体から完了の記録が届いても、整備済みではなく停止と示す", async () => {
    mountCard()
    manual()
    await answerCheck("/a", NO_PROPOSAL)
    act(() => doberman().stopAutoPatrol("/a"))
    await bodyDone()
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    expect(maintained()).toBe(false)
    expect(screen.getByText(/停止しました。整備済みの分は残ります/)).toBeTruthy()
  })

  it("整理案と更新案が両方終わらなければ、それぞれを言い分け、一方のやり直しで本体の結果は変わらない", async () => {
    mountCard()
    manual()
    await bodyDone()
    await answerCheck("/a", { ...PROPOSAL, tidy_start: TIDY })
    await generating("sk1-proposal")
    await generating("sk1-tidy")
    await finishChat("sk1-proposal", "not_sent", "busy")
    await finishChat("sk1-tidy", "failed")
    await settle()
    expect([screen.queryByText(NOT_STARTED), screen.queryByText(FAILED)].every(Boolean)).toBe(true)
    expect(doberman().lastPatrols["/a"]?.run?.outcome).toBe("done")
    await arriveAgain(NO_PROPOSAL)
    expect(maintained()).toBe(true)
  })

  it("問い合わせに失敗したら、更新提案はありませんと言い切らない", async () => {
    mountCard()
    arrive("/a")
    await waitFor(() => expect(mock.due).toHaveLength(1))
    await act(async () => { mock.due[0].answer.reject(new Error("closed")) })
    await settle()
    expect(doberman().proposalStatus["/a"]?.status).toBe("no_proposal")
    expect([maintained(), noProposal()]).toEqual([false, false])
    expect(screen.getByText(/整備結果の取得に失敗しました/)).toBeTruthy()
  })
})
