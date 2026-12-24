// @vitest-environment jsdom
// 1 回の整備（#257）: 自動は到達時の時期の問い合わせから、今回の本体（フォルダの整備と、議事録で確定した事実の
// キーコンテクストへの自動反映、Issue #312）・問い合わせに載った判定が裏で起動した整理の会話の最初のターンがすべて
// 終わるまでを 1 つの整備として扱い、重複の防止・完了・停止に共用する。手動の「今すぐ整備する」は本体だけ（Issue #315）。
// 本物の WorkspaceFocusProvider と DobermanChatProvider に載せ、CLI の helper・会話の transport・applog だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, screen, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useDobermanChat, type DobermanChatContextType } from "@/hooks/useDobermanChat"
import { DobermanKeyContextNotes, DobermanOrganizeStatus, DobermanPendingRequests } from "@/components/ai-agent/doberman-sniff-section"
import { useWorkspaceFocus, type WorkspaceFocusContextType } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { dobermanPatrolAllResult, type DobermanPatrolAllResult, type DobermanContextCheck, type DobermanPatrolDue, type DobermanPatrolRun, type DobermanTidyStart } from "@/lib/doberman"
import type { DobermanJob, DobermanTurn } from "@/lib/doberman-jobs"

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void; reject: (error: unknown) => void }
type Body = { projectDir: string; manual?: boolean; onResult: (result: DobermanPatrolAllResult) => void; onTidyAssigned?: (tidy: DobermanTidyStart) => void; onClose: () => void; onError: (e: unknown) => void; cancel: ReturnType<typeof vi.fn> }
const mock = vi.hoisted(() => ({
  due: [] as { projectDir: string; answer: Deferred<DobermanPatrolDue> }[],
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
    listDobermanJobs: async () => Object.values(mock.jobs),
    stopDobermanTurn: async (job: DobermanJob) => { mock.stops.push(job.chatKey) },
    closeDobermanChat: async () => {},
  }
})
vi.mock("@/lib/chat-journal", () => ({ loadChats: async () => [] }))
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  runDobermanPatrolDue: ({ projectDir }: { projectDir: string }) => {
    const answer = later<DobermanPatrolDue>()
    mock.due.push({ projectDir, answer })
    return answer.promise
  },
  runDobermanContextStatus: async () => ({ key_context: { files: {}, total: 0, limit: 5000, over: false, unreadable: [] }, waiting: [] }),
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

const NONE: DobermanContextCheck = { status: "none", waiting: [] }
const TIDY = { chat_key: "sk1-tidy", text: "整理して" }
/** 整理の会話を割り当てた判定。 */
const WITH_TIDY: DobermanContextCheck = { ...NONE, tidy_start: TIDY }
/** 議事録で確定した事実の自動反映が要る判定（Issue #312）。 */
const REFLECT: DobermanContextCheck = { status: "due", waiting: [] }
const answerDue = async (projectDir: string, due: boolean, context?: DobermanContextCheck) => {
  await waitFor(() => expect(mock.due.some(row => row.projectDir === projectDir)).toBe(true))
  await act(async () => { lastOf(mock.due, projectDir).answer.resolve({ due, reason: due ? "changed" : "not_yet", last: null, ...(context && { context }) }) })
}
const finishBody = (projectDir: string) => act(async () => {
  const body = lastOf(mock.bodies, projectDir)
  body.onResult(dobermanPatrolAllResult({ outcome: "done", run_id: `run-${mock.bodies.indexOf(body)}`, targets: {} }))
  body.onClose()
})
/** 生成中になった（送った snapshot を取り込んだ）のを待つ。 */
const generating = (chatKey: string) => waitFor(() => expect(doberman().jobs[chatKey]?.turns.at(-1)?.status).toBe("streaming"))
/** 会話の最初のターンを終える。poll が取り込むまで待つ。 */
const finishChat = async (chatKey: string, status: DobermanTurn["status"] = "completed") => {
  const job = mock.jobs[chatKey]
  mock.jobs[chatKey] = jobOf(job.projectDir, chatKey, job.revision + 1, [turnOf(status)])
  await waitFor(() => expect(doberman().jobs[chatKey]?.turns.at(-1)?.status).toBe(status))
}
const runFinished = (projectDir: string) => mock.log.filter(line => line.startsWith("[doberman-auto-patrol] run_finished ") && line.endsWith(`project=${projectDir}`))

beforeEach(() => {
  mock.due = []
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
    ["本体 → 整理", ["body", "sk1-tidy"]],
    ["整理 → 本体", ["sk1-tidy", "body"]],
  ])("自動: %s の順に終わっても、最後の処理が終わるまで整備中のまま", async (_name, order) => {
    mount()
    arrive("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined() // 問い合わせだけの間は出さない
    await answerDue("/a", true, WITH_TIDY)
    await generating("sk1-tidy")
    for (const [index, step] of order.entries()) {
      expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: false })
      if (step === "body") await finishBody("/a")
      else await finishChat(step)
      if (index < order.length - 1) expect(runFinished("/a")).toEqual([])
    }
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=body,chat:sk1-tidy project=/a"])
  })

  it("手動: 本体だけを起動し、本体が終わると次の手動を受け付ける（Issue #315 AC-2）", async () => {
    mount()
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
    await settle()
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(mock.due).toEqual([]) // 手動の整備はキーコンテクストを判定しない
    expect(mock.starts).toEqual([])
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=manual outcome=done tasks=body project=/a"])
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
  })

  it("Issue #312: フォルダの整備が要らなくても、自動反映が要れば本体を起動し、本体が終わるまで整備中。会話は作らない", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, REFLECT)
    expect(mock.bodies.map(body => [body.projectDir, body.manual])).toEqual([["/a", false]])
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: false })
    await settle()
    expect(mock.starts).toEqual([])
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=body project=/a"])
  })

  it("本体なしで整理のみ: 時期でなくても判定が起動した会話が終わるまで整備中", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, WITH_TIDY)
    await generating("sk1-tidy")
    expect(mock.bodies).toHaveLength(0)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    await finishChat("sk1-tidy")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=chat:sk1-tidy project=/a"])
  })

  it("整理なし: 本体の終わりで終わる。対象なし: 問い合わせの答えで終わり、整備中を出さない（idle と failed を区別する）", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", true)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    arrive("/b")
    await answerDue("/b", false, NONE)
    expect(doberman().autoPatrols["/b"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=body project=/a"])
    expect(runFinished("/b")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=idle tasks=- project=/b"])
  })
})

describe("自動反映の直後の整理（Issue #506）", () => {
  const assign = (tidy = TIDY) => act(async () => { lastOf(mock.bodies, "/a").onTidyAssigned?.(tidy) })

  it("AC-1・AC-9: 本体の終わりを待たずに会話を起動し、両方が終わるまで 1 回の整備として扱う", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, REFLECT)
    await assign()
    await generating("sk1-tidy")
    expect(mock.sends).toEqual(["sk1-tidy"])
    expect(doberman().tidyStatus["/a"]).toEqual({ status: "checking" })
    expect(mock.log).toContain("[doberman-auto-patrol] context_tidy_assigned chat=sk1-tidy project=/a")
    await finishBody("/a")
    expect(runFinished("/a")).toEqual([])
    await finishChat("sk1-tidy")
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=done tasks=body,chat:sk1-tidy project=/a"])
  })

  it("AC-3: 知らせと案件の再表示が重なっても、最初の依頼は 1 回だけ送る", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, REFLECT)
    await assign()
    arrive("/b")
    arrive("/a")
    await assign()
    await generating("sk1-tidy")
    await settle()
    expect(mock.due.filter(row => row.projectDir === "/a")).toHaveLength(1)
    expect(mock.starts).toEqual(["sk1-tidy"])
    expect(mock.sends).toEqual(["sk1-tidy"])
  })

  it("止めた整備では起動しない", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, REFLECT)
    act(() => doberman().stopAutoPatrol("/a"))
    await assign()
    await settle()
    expect(mock.starts).toEqual([])
    expect(doberman().tidyStatus["/a"]).toEqual({ status: "stopped" })
  })

  it("AC-10: 手動の整備では起動しない", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    await assign()
    await settle()
    expect(mock.starts).toEqual([])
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
    await answerDue("/a", false, REFLECT)
    arrive("/b")
    arrive("/a")
    await settle()
    expect(mock.due.map(row => row.projectDir)).toEqual(["/a", "/b"])
    expect(mock.log).toContain("[doberman-auto-patrol] arrived skipped=busy project=/a")
    let started: unknown
    act(() => { doberman().startManualPatrol("/a"); started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: false, reason: "running", retry: "after_finish" })
    expect(mock.bodies).toHaveLength(1) // 自動反映の本体だけ
    // /b は /a の整備に関係なく手動を受け付ける（/b は問い合わせ中なので、答えの後）
    await answerDue("/b", false)
    act(() => { started = doberman().startManualPatrol("/b") })
    expect(started).toEqual({ accepted: true })
  })

  it("古い知らせが新しい整備を消さない（前回の本体の終わりが重ねて届いても、今回は整備中のまま）", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    const first = mock.bodies[0]
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    act(() => { doberman().startManualPatrol("/a") })
    await act(async () => { first.onClose(); first.onError(new Error("late")) })
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
    expect(runFinished("/a")).toHaveLength(1)
  })

  it("整理の会話の起動の途中に次の到達の判定が同じ会話を答えても、起動し直さない（Issue #315 AC-4）", async () => {
    const gate = later<void>()
    mock.startGates["sk1-tidy"] = gate.promise
    mount()
    arrive("/a")
    await answerDue("/a", false, WITH_TIDY)
    await waitFor(() => expect(mock.starts).toEqual(["sk1-tidy"]))
    arrive("/b")
    arrive("/a") // 整備の途中なので尋ねない
    await settle()
    expect(mock.due.filter(row => row.projectDir === "/a")).toHaveLength(1)
    await act(async () => { gate.resolve() })
    await generating("sk1-tidy")
    expect(mock.starts).toEqual(["sk1-tidy"])
  })
})

describe("失敗しても残りを追う（#257 AC-3）", () => {
  it("手動の本体の失敗は失敗として終える", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    act(() => lastOf(mock.bodies, "/a").onError(new Error("spawn failed")))
    await waitFor(() => expect(doberman().lastPatrols["/a"]).toEqual({ ended: { startedAt: expect.any(Number) as number, status: "failed", error: "spawn failed" } }))
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=manual outcome=failed tasks=body failed=body project=/a"])
  })

  it("会話の起動拒否は、その処理の終わりとして残りを追い、終わった後は整備中にも成功にもならない", async () => {
    mock.startFails.add("sk1-tidy")
    mount()
    arrive("/a")
    await answerDue("/a", true, WITH_TIDY)
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] context_tidy_start_failed chat=sk1-tidy project=/a"))
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    await finishBody("/a")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(doberman().tidyStatus["/a"]).toEqual({ status: "failed" })
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=failed tasks=body,chat:sk1-tidy failed=chat:sk1-tidy project=/a"])
  })

  it("生成途中の失敗も、その処理の失敗として終える", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false, WITH_TIDY)
    await generating("sk1-tidy")
    await finishChat("sk1-tidy", "failed")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(doberman().tidyStatus["/a"]).toEqual({ status: "failed" })
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=failed tasks=chat:sk1-tidy failed=chat:sk1-tidy project=/a"])
  })

  it("問い合わせの失敗も失敗として終える", async () => {
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.due).toHaveLength(1))
    await act(async () => { mock.due[0].answer.reject(new Error("closed")) })
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=auto outcome=failed tasks=- failed=due project=/a"])
  })
})

describe("一度の停止で今回の整備を止める（#257 AC-5・AC-6）", () => {
  it("照会中に止めると、答えの後に本体も会話も起動せず、本体の記録・当日停止を変えない", async () => {
    mount()
    arrive("/a")
    act(() => doberman().stopAutoPatrol("/a"))
    await answerDue("/a", true, { ...REFLECT, tidy_start: TIDY })
    await settle()
    expect(mock.bodies).toHaveLength(0)
    expect(mock.starts).toEqual([])
    expect(mock.stopped).toEqual([])
    expect(doberman().lastPatrols["/a"]).toEqual({ run: null })
    expect(doberman().tidyStatus["/a"]).toEqual({ status: "stopped" })
    expect(mock.log).toEqual(expect.arrayContaining([
      "[doberman-auto-patrol] due skipped=stopped project=/a",
      "[doberman-auto-patrol] context_tidy_start skipped=stopped chat=sk1-tidy project=/a",
      "[doberman-auto-patrol] run_finished trigger=auto outcome=stopped tasks=- project=/a",
    ]))
  })

  it("手動の整備を止めると、本体を落として記録を頼み、落ちたら終える（手動は今回限りの停止）", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a") })
    act(() => doberman().stopAutoPatrol("/a"))
    expect(mock.bodies[0].cancel).toHaveBeenCalledTimes(1)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping", manual: true }) // 停止要求だけでは終えない
    await act(async () => { mock.bodies[0].onClose() })
    await waitFor(() => expect(mock.stopped).toEqual(["/a"]))
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    expect(runFinished("/a")).toEqual(["[doberman-auto-patrol] run_finished trigger=manual outcome=stopped tasks=body project=/a"])
  })

  it("会話の起動中に止めると、送らずに終える", async () => {
    const gate = later<void>()
    mock.startGates["sk1-tidy"] = gate.promise
    mount()
    arrive("/a")
    await answerDue("/a", false, WITH_TIDY)
    await waitFor(() => expect(mock.starts).toEqual(["sk1-tidy"]))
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
    await answerDue("/a", true, WITH_TIDY)
    await generating("sk1-tidy")
    await finishBody("/a")
    const last = doberman().lastPatrols["/a"]
    expect(last?.run?.run_id).toBe("run-0")
    act(() => doberman().stopAutoPatrol("/a"))
    await waitFor(() => expect(mock.stops).toEqual(["sk1-tidy"]))
    expect(mock.stopped).toEqual([])
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping" })
    await finishChat("sk1-tidy", "stopped")
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(doberman().lastPatrols["/a"]).toEqual(last) // 完成済みの成果は残す
    expect(doberman().tidyStatus["/a"]).toEqual({ status: "stopped" })
    expect(mock.stops).toEqual(["sk1-tidy"]) // 通常の会話は止めない
    expect(doberman().jobs["sk1-user"]?.turns.at(-1)?.status).toBe("streaming") // 終わりを待たない
    expect(runFinished("/a")[0]).toContain("outcome=stopped")
  })

  it.each([["フォルダの整備が要る", true, undefined], ["キーコンテクストの自動反映だけが要る（Issue #312）", false, REFLECT]] as const)(
    "自動の本体（%s）の停止は記録を頼む（当日停止にするかは CLI が決める）", async (_name, due, context) => {
      mount()
      arrive("/a")
      await answerDue("/a", due, context)
      act(() => doberman().stopAutoPatrol("/a"))
      expect(mock.bodies[0].cancel).toHaveBeenCalledTimes(1)
      await act(async () => { mock.bodies[0].onClose() })
      await waitFor(() => expect(mock.stopped).toEqual(["/a"]))
      await waitFor(() => expect(doberman().lastPatrols["/a"]?.ended).toMatchObject({ status: "stopped", recorded: true }))
      expect(doberman().autoPatrols["/a"]).toBeUndefined()
    })

  it("通常の会話（返信・手動の更新依頼）は整備に含めず、整備の完了も停止も妨げない", async () => {
    mount()
    arrive("/a")
    await answerDue("/a", false)
    mock.jobs["sk1-reply"] = jobOf("/a", "sk1-reply", 2, [turnOf("streaming")])
    await waitFor(() => expect(doberman().jobs["sk1-reply"]).toBeDefined())
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: true })
    act(() => doberman().stopAutoPatrol("/a"))
    await settle()
    expect(mock.stops).toEqual([]) // 整備の停止は会話を止めない
  })
})

// 主表示は本体と整理案の終わり方で決める（#260）。整備欄を同じ provider に載せて確かめる。
describe("整備全体が成功していなければ整備済みと出さない（#260）", () => {
  const FAILED = /整理の案を作成できませんでした/
  const STOPPED = /整理の案の作成を停止しました/
  const mountCard = () => {
    view = renderHook(() => ({ focus: useWorkspaceFocus(), doberman: useDobermanChat() }), { wrapper: ({ children }: { children: ReactNode }) =>
      <WorkspaceFocusProvider><DobermanChatProvider>{children}<DobermanPendingRequests projectDir="/a" /><DobermanKeyContextNotes projectDir="/a" /><DobermanOrganizeStatus projectDir="/a" /></DobermanChatProvider></WorkspaceFocusProvider> })
  }
  const RECORD = { run_id: "r", outcome: "done" as const, targets: { work: { state: "done" as const } } }
  const bodyDone = () => act(async () => {
    const body = lastOf(mock.bodies, "/a")
    body.onResult(dobermanPatrolAllResult(RECORD))
    body.onClose()
  })
  const manual = () => act(() => { doberman().startManualPatrol("/a") })
  const maintained = () => screen.queryByText("整備済み") !== null
  const arriveAgain = async (context?: DobermanContextCheck, last: DobermanPatrolRun = RECORD) => {
    const asked = mock.due.filter(row => row.projectDir === "/a").length
    arrive("/b")
    arrive("/a")
    await waitFor(() => expect(mock.due.filter(row => row.projectDir === "/a")).toHaveLength(asked + 1))
    await act(async () => { lastOf(mock.due, "/a").answer.resolve({ due: false, reason: "not_yet", last, ...(context && { context }) }) })
    await settle()
  }

  it("Issue #312 AC-5: 「提案を確認する」は出さず、確定した内容は自動整備が反映すると案内する", async () => {
    mountCard()
    expect(screen.queryByRole("button", { name: "提案を確認する" })).toBeNull()
    expect(screen.queryByRole("button", { name: "提案を見送る" })).toBeNull()
    expect(screen.getByText(/議事録で確定した内容は、自動整備が反映します。ほかの変更は、会話で依頼すると内容を確認してから保存します。/)).toBeTruthy()
    await arriveAgain(NONE)
    expect(screen.queryByText("更新提案はありません")).toBeNull()
    expect(screen.queryByRole("region", { name: "確認依頼" })).toBeNull()
  })

  it("整理案の生成が失敗したら、整理案を作れなかったと案内し、次の判定で作り直せたら消える", async () => {
    mountCard()
    await arriveAgain(WITH_TIDY)
    await generating("sk1-tidy")
    await finishChat("sk1-tidy", "failed")
    await settle()
    expect(maintained()).toBe(false)
    expect(screen.getByText(FAILED)).toBeTruthy()
    await arriveAgain() // 判定を省いた開き直しでは戻らない
    expect(screen.getByText(FAILED)).toBeTruthy()
    await arriveAgain(NONE)
    expect(screen.queryByText(FAILED)).toBeNull()
  })

  it("到達時の整備に残った整理案の処理を止めたら、中断と案内する", async () => {
    mountCard()
    await arriveAgain(WITH_TIDY)
    await generating("sk1-tidy")
    act(() => doberman().stopAutoPatrol("/a"))
    await finishChat("sk1-tidy", "stopped")
    await settle()
    expect(maintained()).toBe(false)
    expect(screen.getByText(STOPPED)).toBeTruthy()
  })

  it("本体が記録を残さず失敗したら、開き直しても、前回の成功から整備済みに戻さない", async () => {
    mountCard()
    manual()
    act(() => lastOf(mock.bodies, "/a").onError(new Error("spawn failed")))
    await settle()
    expect(screen.getByText(/整備が完了しませんでした（spawn failed）/)).toBeTruthy()
    await arriveAgain(NONE)
    expect(maintained()).toBe(false)
    expect(screen.getByText(/整備が完了しませんでした（spawn failed）/)).toBeTruthy()
    // 別の画面・CLI の後の整備が成功していれば、その記録に替わる
    await arriveAgain(NONE, { ...RECORD, run_id: "later", started_at: new Date(Date.now() + 60_000).toISOString() })
    expect(screen.queryByText(/整備が完了しませんでした/)).toBeNull()
  })

  it("止めた本体から完了の記録が届いても、整備済みではなく停止と示す", async () => {
    mountCard()
    manual()
    act(() => doberman().stopAutoPatrol("/a"))
    await bodyDone()
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    expect(maintained()).toBe(false)
    expect(screen.getByText(/停止しました。整備済みの分は残ります/)).toBeTruthy()
  })

  it("問い合わせに失敗したら、取得に失敗したと示す", async () => {
    mountCard()
    arrive("/a")
    await waitFor(() => expect(mock.due).toHaveLength(1))
    await act(async () => { mock.due[0].answer.reject(new Error("closed")) })
    await settle()
    expect(maintained()).toBe(false)
    expect(screen.getByText(/整備結果の取得に失敗しました/)).toBeTruthy()
  })
})
