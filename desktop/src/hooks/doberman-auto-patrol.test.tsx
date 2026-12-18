// @vitest-environment jsdom
// 自動整備（#3489）: プロジェクトへの到達だけで CLI に時期を尋ね、時期なら 1 つ起動する。判断は CLI が持つ。
// 本物の WorkspaceFocusProvider と DobermanChatProvider に載せ、CLI の helper と applog だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useDobermanChat, type DobermanChatContextType } from "@/hooks/useDobermanChat"
import { dobermanPatrolAllResult, type DobermanPatrolAllPayload, type DobermanPatrolAllResult } from "@/lib/doberman"
import { useWorkspaceFocus, type WorkspaceFocusContextType } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"

type DueAnswer = { due: boolean; reason: string; checkId?: string; context?: import("@/lib/doberman").DobermanContextCheck }
type AutoPatrolHandlers = { projectDir: string; manual?: boolean; checkId?: string; onResult: (result: DobermanPatrolAllResult) => void; onClose: () => void; onError: (e: unknown) => void }
const mock = vi.hoisted(() => ({
  due: {} as Record<string, DueAnswer | Error | Promise<DueAnswer>>,
  /** あれば時期の答えをこれが解けるまで遅らせる（#226 AC-2）。 */
  dueGate: undefined as Promise<void> | undefined,
  dueCalls: [] as string[],
  autoPatrols: [] as { options: AutoPatrolHandlers; cancel: ReturnType<typeof vi.fn> }[],
  stopped: [] as string[],
  log: [] as string[],
  reads: [] as string[],
}))
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => [] }))
vi.mock("@/hooks/useListenSession", () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock("@/hooks/useMinutesJob", () => ({ useMinutesJob: () => ({ results: {} }) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: async (line: string) => { mock.log.push(line) } }))
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  runDobermanContextStatus: async ({ projectDir }: { projectDir: string }) => {
    mock.reads.push(projectDir)
    return { key_context: { files: {}, total: 0, limit: 5000, over: false, unreadable: [] }, waiting: [] }
  },
  runDobermanListChats: async () => ({ conversations: [], invalid: [] }),
  runDobermanPatrolDue: async ({ projectDir }: { projectDir: string }) => {
    mock.dueCalls.push(projectDir)
    if (mock.dueGate) await mock.dueGate
    const answer = mock.due[projectDir] ?? { due: true, reason: "first" }
    if (answer instanceof Error) throw answer
    return answer
  },
  runDobermanAutoPatrol: (options: AutoPatrolHandlers) => {
    const cancel = vi.fn()
    mock.autoPatrols.push({ options, cancel })
    return { cancel }
  },
  runDobermanPatrolStopped: async ({ projectDir }: { projectDir: string }) => { mock.stopped.push(projectDir); return true },
}))

const wrapper = ({ children }: { children: ReactNode }) =>
  <WorkspaceFocusProvider><DobermanChatProvider>{children}</DobermanChatProvider></WorkspaceFocusProvider>
let view: { result: { current: { focus: WorkspaceFocusContextType; doberman: DobermanChatContextType } } }
const mount = () => { view = renderHook(() => ({ focus: useWorkspaceFocus(), doberman: useDobermanChat() }), { wrapper }) }
const focus = () => view.result.current.focus
const doberman = () => view.result.current.doberman
const arrive = (path: string) => act(() => focus().selectProject(path))

beforeEach(() => {
  mock.due = {}
  mock.dueGate = undefined
  mock.dueCalls = []
  mock.autoPatrols = []
  mock.stopped = []
  mock.log = []
  mock.reads = []
})
afterEach(cleanup)

describe("自動整備のきっかけ（#3489）", () => {
  it("AC-7: 到達で時期なら 1 つ起動する。同じ案件の選び直し・タブの切り替えでは尋ねも起動もしない", async () => {
    mount()
    expect(mock.dueCalls).toEqual([])
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running" })
    arrive("/a")
    act(() => focus().setAgent("plan"))
    act(() => focus().setAgent("meeting"))
    act(() => focus().setAgent("plan"))
    await act(async () => {})
    expect(mock.dueCalls).toEqual(["/a"])
    expect(mock.autoPatrols).toHaveLength(1)
    // 終わると消える（「作業」の一覧では終了の行に移る）。
    act(() => { mock.autoPatrols[0].options.onResult(dobermanPatrolAllResult({ outcome: "done" })); mock.autoPatrols[0].options.onClose() })
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(mock.log).toEqual(expect.arrayContaining([
      "[doberman-auto-patrol] arrived project=/a",
      "[doberman-auto-patrol] due due=true reason=first check_id=- last=none context=- project=/a",
      "[doberman-auto-patrol] started trigger=auto check_id=- project=/a",
      "[doberman-auto-patrol] finished outcome=done project=/a",
    ]))
  })

  it("#238 AC-8: 判定から起こす自動整備へ、CLI が返した確認の識別子をそのまま渡す。無ければ渡さず、手動にも渡さない", async () => {
    mock.due["/a"] = { due: true, reason: "changed", checkId: "0f1e" }
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    expect(mock.autoPatrols[0].options).toMatchObject({ projectDir: "/a", checkId: "0f1e" })
    expect(mock.autoPatrols[0].options.manual).toBeFalsy()
    expect(mock.log).toEqual(expect.arrayContaining([
      "[doberman-auto-patrol] due due=true reason=changed check_id=0f1e last=none context=- project=/a",
      "[doberman-auto-patrol] started trigger=auto check_id=0f1e project=/a",
    ]))
    act(() => { mock.autoPatrols[0].options.onResult(dobermanPatrolAllResult({ outcome: "done" })); mock.autoPatrols[0].options.onClose() })
    // 識別子の無い答え（旧 CLI・再開）では渡さない
    mock.due["/c"] = { due: true, reason: "resume" }
    arrive("/c")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(2))
    expect(mock.autoPatrols[1].options.checkId).toBeUndefined()
    act(() => { mock.autoPatrols[1].options.onResult(dobermanPatrolAllResult({ outcome: "done" })); mock.autoPatrols[1].options.onClose() })
    act(() => doberman().startManualPatrol("/a"))
    expect(mock.autoPatrols[2].options).toMatchObject({ manual: true, checkId: undefined })
  })

  it("#238 AC-5: 同じ案件に 60 分以上いるだけでは尋ねも起動もしない（時計は CLI の確認時刻だけが持つ）", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      mock.due["/a"] = { due: false, reason: "recently_checked" }
      mount()
      arrive("/a")
      await waitFor(() => expect(mock.dueCalls).toEqual(["/a"]))
      await act(async () => { await vi.advanceTimersByTimeAsync(61 * 60 * 1000) })
      expect(mock.dueCalls).toEqual(["/a"])
      expect(mock.autoPatrols).toHaveLength(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it("#221 AC-4・#237: Doberman を開かずに着いても自動整備が走り、終わったら整備欄を読み直して案件ごとに保持する（件数は数えない）", async () => {
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    const before = mock.reads.length
    act(() => { mock.autoPatrols[0].options.onResult(dobermanPatrolAllResult({ outcome: "done" })); mock.autoPatrols[0].options.onClose() })
    expect(mock.reads.slice(before)).toEqual(["/a"])
  })

  it("時期でなければ起動しない。判断は CLI の due だけで、理由は applog に残すだけ", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet" }
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=not_yet check_id=- last=none context=- project=/a"))
    expect(mock.autoPatrols).toHaveLength(0)
  })

  it("Issue #312: フォルダの整備が要らなくても、キーコンテクストの自動反映が要れば本体を 1 つ起動する。会話は作らない", async () => {
    const keyContext = { files: {}, total: 0, limit: 5000, over: false, unreadable: [] }
    mock.due["/a"] = { due: false, reason: "not_yet", context: { status: "due", waiting: [], key_context: keyContext } }
    mock.due["/b"] = { due: false, reason: "not_yet", context: { status: "none", waiting: [], key_context: keyContext } }
    mock.due["/c"] = { due: false, reason: "not_yet", context: { status: "failed", reason: "OSError" } }
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    expect(mock.autoPatrols[0].options).toMatchObject({ projectDir: "/a", manual: false })
    expect(mock.autoPatrols[0].options.checkId).toBeUndefined()
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: false })
    expect(mock.log).toContain("[doberman-auto-patrol] context status=due project=/a")
    expect(doberman().tidyStatus["/a"]).toBeUndefined()
    expect(doberman().jobs).toEqual({})
    act(() => { mock.autoPatrols[0].options.onResult(dobermanPatrolAllResult({ outcome: "done", reason: "not_yet" })); mock.autoPatrols[0].options.onClose() })
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    // 反映が要らない・判定に失敗した案件では起動しない。失敗は今回の整備の失敗として残す
    arrive("/b")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] context status=none project=/b"))
    arrive("/c")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] context status=failed reason=OSError project=/c"))
    expect(mock.log).toContain("[doberman-auto-patrol] run_finished trigger=auto outcome=failed tasks=- failed=due project=/c")
    expect(mock.autoPatrols).toHaveLength(1)
  })

  it("AC-10: 設定で止めた案件（CLI が due=false の disabled を返す）は起動しない", async () => {
    mock.due["/a"] = { due: false, reason: "disabled" }
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.dueCalls).toEqual(["/a"]))
    await act(async () => {})
    expect(mock.autoPatrols).toHaveLength(0)
  })

  it("別の案件へ移って戻れば尋ね直すが、同じ案件で動いていれば尋ねない（CLI は実行中を resume と答えるため）", async () => {
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    arrive("/b")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(2))
    arrive("/a")
    await act(async () => {})
    expect(mock.dueCalls).toEqual(["/a", "/b"])
    expect(mock.log).toContain("[doberman-auto-patrol] arrived skipped=busy project=/a")
    expect(mock.autoPatrols).toHaveLength(2)
  })

  it("手動の整備が動いていれば起動しない。自動整備の間は手動の整備を始めない", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    arrive("/a")
    await act(async () => {})
    expect(mock.dueCalls).toEqual([])
    expect(mock.autoPatrols.map(run => run.options.manual)).toEqual([true])
    await act(async () => { mock.autoPatrols[0].options.onClose() })
    arrive("/b")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(2))
    act(() => doberman().startManualPatrol("/b"))
    expect(mock.autoPatrols).toHaveLength(2)
  })

  it("AC-8: 停止はプロセスを落とし、終わってから利用者の停止を CLI に記録させる", async () => {
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    act(() => doberman().stopAutoPatrol("/a"))
    expect(mock.autoPatrols[0].cancel).toHaveBeenCalledTimes(1)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping" })
    expect(mock.stopped).toEqual([])
    await act(async () => { mock.autoPatrols[0].options.onClose() })
    await waitFor(() => expect(mock.stopped).toEqual(["/a"]))
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] stop_recorded recorded=true project=/a"))
    expect(mock.log).toContain("[doberman-auto-patrol] finished outcome=stopped project=/a")
  })

  it("時期の判定に失敗しても起動せず、理由を applog に残す", async () => {
    mount()
    const original = mock.due
    mock.due = new Proxy(original, { get: () => { throw new Error("closed") } })
    arrive("/a")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due_failed detail=closed project=/a"))
    expect(mock.autoPatrols).toHaveLength(0)
  })
})

describe("確認日時は Desktop で扱わない（#248）", () => {
  it("AC-3: 確認日時を状態にも applog にも持たない。A → B → A で A の応答が遅れても混ざらず、追加の CLI 呼び出しは無い", async () => {
    let answerA!: (value: DueAnswer) => void
    mock.due["/a"] = new Promise(resolve => { answerA = resolve })
    mock.due["/b"] = { due: false, reason: "not_yet" }
    mount()
    expect("patrolChecks" in doberman()).toBe(false)
    arrive("/a")
    arrive("/b")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=not_yet check_id=- last=none context=- project=/b"))
    arrive("/a")
    await act(async () => { answerA({ due: false, reason: "recently_checked" }) })
    expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=recently_checked check_id=- last=none context=- project=/a")
    expect(mock.dueCalls).toEqual(["/a", "/b"])
    expect(mock.autoPatrols).toHaveLength(0)
    expect(mock.log.some(line => line.includes("checked_at"))).toBe(false)
  })

  it.each(["done", "unfinished", "error", "stop"] as const)("AC-4: 自動整備の終わり方が %s でも finished に確認日時を書かず、--due・読み取りを増やさない", async (end) => {
    mock.due["/a"] = { due: true, reason: "changed", checkId: "0f1e" }
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    const run = mock.autoPatrols[0]
    expect(run.options.checkId).toBe("0f1e")
    const [dues, reads] = [mock.dueCalls.length, mock.reads.length]
    if (end === "done" || end === "unfinished") act(() => { run.options.onResult(dobermanPatrolAllResult({ outcome: end })); run.options.onClose() })
    if (end === "error") act(() => { run.options.onError(new Error("spawn failed")) })
    if (end === "stop") { act(() => doberman().stopAutoPatrol("/a")); act(() => { run.options.onClose() }) }
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    await act(async () => {})
    expect(mock.dueCalls).toHaveLength(dues)
    expect(mock.reads.length - reads).toBeLessThanOrEqual(1) // 整備の後の読み直し（#237）だけ
    const finished = mock.log.filter(line => line.startsWith("[doberman-auto-patrol] finished "))
    expect(finished).toHaveLength(1)
    expect(finished[0]).not.toContain("checked_at")
  })
})

describe("今すぐ整備する（#226）", () => {
  const manualRuns = () => mock.autoPatrols.filter(run => run.options.manual)
  const finishWith = (result?: DobermanPatrolAllPayload) => act(() => {
    if (result) manualRuns()[0].options.onResult(dobermanPatrolAllResult(result))
    manualRuns()[0].options.onClose()
  })

  it.each([
    ["件数未取得・到達前", undefined],
    ["時期ではない（前回 0 件・最終確認直後）", { due: false, reason: "recently_checked" }],
    ["自動整備が無効", { due: false, reason: "disabled" }],
    ["当日停止", { due: false, reason: "stopped_today" }],
  ])("AC-1: %s でも、1 回押すと時期を尋ねずに --all を 1 本起動する", async (_name, due) => {
    if (due) mock.due["/a"] = due
    mount()
    if (due) {
      arrive("/a")
      await waitFor(() => expect(mock.dueCalls).toEqual(["/a"]))
      await act(async () => {})
    }
    act(() => doberman().startManualPatrol("/a"))
    expect(mock.autoPatrols.map(run => run.options.manual)).toEqual([true])
    expect(mock.dueCalls).toEqual(due ? ["/a"] : [])
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
    expect(mock.log).toContain("[doberman-auto-patrol] started trigger=manual project=/a")
  })

  it("AC-2・#257: 連打・自動整備中・時期を尋ねている間は重ねない（手動は --all だけ、#236。照会中も手動を優先しない）", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a"); doberman().startManualPatrol("/a") })
    expect(manualRuns()).toHaveLength(1)
    expect(mock.log).toContain("[doberman-auto-patrol] manual skipped=busy reason=running project=/a")
    // 対象別の整備の入口は Provider に無い（#236）
    expect("startPatrol" in doberman()).toBe(false)
    finishWith({ outcome: "done", targets: {} })
    // 自動整備中
    arrive("/c")
    await waitFor(() => expect(mock.autoPatrols.filter(run => run.options.projectDir === "/c")).toHaveLength(1))
    act(() => doberman().startManualPatrol("/c"))
    expect(manualRuns()).toHaveLength(1)
    // 時期を尋ねている間に押すと断り（理由は checking）、答えが後から届けば自動整備だけが走る（#257）
    let open = () => {}
    mock.dueGate = new Promise(resolve => { open = resolve })
    arrive("/d")
    await waitFor(() => expect(mock.dueCalls).toContain("/d"))
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/d") })
    expect(started).toEqual({ accepted: false, reason: "checking", retry: "after_finish" })
    await act(async () => { open() })
    await waitFor(() => expect(mock.autoPatrols.filter(run => run.options.projectDir === "/d")).toHaveLength(1))
    expect(mock.autoPatrols.filter(run => run.options.projectDir === "/d").map(run => run.options.manual)).toEqual([false])
  })

  it("AC-2: タブの切り替え・別の案件への移動では止めず、戻ると進み具合が見える", async () => {
    mock.due["/b"] = { due: false, reason: "not_yet" }
    mount()
    act(() => doberman().startManualPatrol("/a"))
    act(() => focus().setAgent("meeting"))
    arrive("/b")
    arrive("/a")
    await act(async () => {})
    expect(manualRuns()[0].cancel).not.toHaveBeenCalled()
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "running", manual: true })
  })

  it.each([
    ["完了", { outcome: "done", run_id: "r", targets: { minutes: { state: "done" } } }, "completed"],
    ["未完了", { outcome: "unfinished", reason: "provider_limit", run_id: "r", targets: { minutes: { state: "halted" } } }, "unfinished"],
    ["結果なしで終了", undefined, "failed"],
  ] as const)("AC-3: %s の後に整備欄を読み直し、結果は直近の一括整備に残す（手動だけの結果は持たない、#235）。もう一度押せる", async (_name, result, status) => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    const before = mock.reads.length
    finishWith(result)
    await waitFor(() => expect(mock.reads.slice(before)).toEqual(["/a"]))
    // 整備は本体と提案の判定の両方が終わってから終わる（#257）
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    expect(doberman().lastPatrols["/a"]).toEqual(result
      ? { run: dobermanPatrolAllResult(result).run }
      : { ended: { startedAt: expect.any(Number) as number, status: "failed", error: "closed_without_result" } })
    expect(doberman().lastPatrols["/a"]?.external).toBeUndefined()
    expect(mock.log.some(line => line.startsWith(`[doberman-auto-patrol] finished trigger=manual status=${status} `))).toBe(true)
    act(() => doberman().startManualPatrol("/a"))
    expect(manualRuns()).toHaveLength(2)
  })

  it("AC-3・#235: ほかの整備と重なって始まらなければ、直近の結果を残して知らせを出し、次の整備の結果で知らせを消す", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    finishWith({ outcome: "done", run_id: "r", targets: { minutes: { state: "done" } } })
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.run?.run_id).toBe("r"))
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    act(() => doberman().startManualPatrol("/a"))
    act(() => { manualRuns()[1].options.onResult(dobermanPatrolAllResult({ outcome: "done", reason: "running" })); manualRuns()[1].options.onClose() })
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.external).toBe(true))
    expect(doberman().lastPatrols["/a"]?.run?.run_id).toBe("r")
    expect(mock.log.some(line => line.startsWith("[doberman-auto-patrol] finished trigger=manual status=busy "))).toBe(true)
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    act(() => doberman().startManualPatrol("/a"))
    expect(manualRuns()).toHaveLength(3)
    act(() => { manualRuns()[2].options.onResult(dobermanPatrolAllResult({ outcome: "done", run_id: "r2", targets: {} })); manualRuns()[2].options.onClose() })
    await waitFor(() => expect(doberman().lastPatrols["/a"]).toEqual({ run: expect.objectContaining({ run_id: "r2" }) }))
  })

  it("AC-2・#236・#257: 自動整備が動いている間に押しても受け付けず、理由を返す。前回の知らせは到達の答えで消える", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    act(() => { manualRuns()[0].options.onResult(dobermanPatrolAllResult({ outcome: "done", reason: "running" })); manualRuns()[0].options.onClose() })
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.external).toBe(true))
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols.filter(run => !run.options.manual)).toHaveLength(1))
    // 問い合わせが「実行中」でないと答えたので、前回の知らせは消えている（#260）
    expect(doberman().lastPatrols["/a"]?.external).toBeUndefined()
    let started: unknown
    act(() => { started = doberman().startManualPatrol("/a") })
    expect(started).toEqual({ accepted: false, reason: "running", retry: "after_finish" })
    expect(manualRuns()).toHaveLength(1)
    expect(mock.log).toContain("[doberman-auto-patrol] manual skipped=busy reason=running project=/a")
  })

  it("AC-3: 起動に失敗したら失敗として理由を残す", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    act(() => manualRuns()[0].options.onError(new Error("spawn failed")))
    await waitFor(() => expect(doberman().lastPatrols["/a"]).toEqual({ ended: { startedAt: expect.any(Number) as number, status: "failed", error: "spawn failed" } }))
  })

  it("AC-6: 手動の停止も落とした後に記録を頼む（当日停止にしないかは CLI が台帳の trigger で決める）", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    act(() => doberman().stopAutoPatrol("/a"))
    expect(manualRuns()[0].cancel).toHaveBeenCalledTimes(1)
    expect(doberman().autoPatrols["/a"]).toMatchObject({ status: "stopping", manual: true })
    await act(async () => { manualRuns()[0].options.onClose() })
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.ended).toMatchObject({ status: "stopped" }))
    expect(mock.stopped).toEqual(["/a"])
  })
})
