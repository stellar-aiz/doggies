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

type DueAnswer = { due: boolean; reason: string; checkedAt?: string | null; checkId?: string }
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
  indexes: [] as { target: "work"; pages: string[] }[],
}))
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => [] }))
vi.mock("@/hooks/useListenSession", () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock("@/hooks/useMinutesJob", () => ({ useMinutesJob: () => ({ results: {} }) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: async (line: string) => { mock.log.push(line) } }))
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  runDobermanOverview: async ({ projectDir }: { projectDir: string }) => {
    mock.reads.push(projectDir)
    return { indexes: structuredClone(mock.indexes), targets: {}, key_context: { files: {}, total: 0, limit: 5000, over: false, unreadable: [] }, waiting: [] }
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
/** 別の案件を経て戻る（同じ案件の選び直しでは尋ねないため）。 */
const reArrive = (path: string) => { arrive("/b"); arrive(path) }

beforeEach(() => {
  mock.due = {}
  mock.dueGate = undefined
  mock.dueCalls = []
  mock.autoPatrols = []
  mock.stopped = []
  mock.log = []
  mock.reads = []
  mock.indexes = []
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
      "[doberman-auto-patrol] due due=true reason=first checked_at=- check_id=- last=none project=/a",
      "[doberman-auto-patrol] started trigger=auto check_id=- project=/a",
      "[doberman-auto-patrol] finished outcome=done checked_at=- project=/a",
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
      "[doberman-auto-patrol] due due=true reason=changed checked_at=- check_id=0f1e last=none project=/a",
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
      mock.due["/a"] = { due: false, reason: "recently_checked", checkedAt: "2026-12-15T10:00:00+09:00" }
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
    mock.indexes = [{ target: "work", pages: [".doggies/index/work/ALL_INDEX.md"] }]
    act(() => { mock.autoPatrols[0].options.onResult(dobermanPatrolAllResult({ outcome: "done" })); mock.autoPatrols[0].options.onClose() })
    await waitFor(() => expect(doberman().overviews["/a"]?.indexes).toEqual(mock.indexes))
    expect(mock.reads.slice(before)).toEqual(["/a"])
  })

  it("時期でなければ起動しない。判断は CLI の due だけで、理由は applog に残すだけ", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet" }
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=not_yet checked_at=- check_id=- last=none project=/a"))
    expect(mock.autoPatrols).toHaveLength(0)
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
    expect(mock.log).toContain("[doberman-auto-patrol] finished outcome=stopped checked_at=- project=/a")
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

describe("最終確認日時（#225）", () => {
  const at = (hour: number, minute = 0) => `2026-12-15T${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}:00+09:00`

  it("AC-1: 変更なしなら返された日時を持つ。タブの切り替え・同じ案件の選び直しでは置き換えない", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet", checkedAt: at(9) }
    mount()
    arrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]).toEqual({ checkedAt: at(9) }))
    act(() => focus().setAgent("plan"))
    act(() => focus().setAgent("meeting"))
    arrive("/a")
    await act(async () => {})
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(9))
    expect(mock.dueCalls).toEqual(["/a"])
  })

  it("AC-2: A → B → A で A の応答が遅れても B に混ざらず、戻ると A の日時。記録なしは null（未確認）", async () => {
    let answerA!: (value: DueAnswer) => void
    mock.due["/a"] = new Promise(resolve => { answerA = resolve })
    mock.due["/b"] = { due: false, reason: "not_yet", checkedAt: null }
    mount()
    arrive("/a")
    arrive("/b")
    await waitFor(() => expect(doberman().patrolChecks["/b"]).toEqual({ checkedAt: null }))
    arrive("/a")
    await act(async () => { answerA({ due: false, reason: "recently_checked", checkedAt: at(9) }) })
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(9))
    expect(doberman().patrolChecks["/b"]?.checkedAt).toBeNull()
  })

  it("AC-2: 取得に失敗したら既知の日時を残して失敗を示し、次の取得で失敗を消す", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet", checkedAt: at(9) }
    mount()
    arrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(9)))
    mock.due["/a"] = new Error("spawn failed")
    reArrive("/a")
    // 取得の失敗は同じ問い合わせが運ぶ直近の一括整備の欄に出す（#235）。
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.failed).toContain("spawn failed"))
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(9))
    mock.due["/a"] = { due: false, reason: "recently_checked", checkedAt: at(9) }
    reArrive("/a")
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.failed).toBeUndefined())
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(9))
  })

  it("AC-5: 変更ありなら実行中は前回の日時のまま、成功の知らせで確認した日時に替える。--due・読み取りは増やさない", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet", checkedAt: at(8) }
    mount()
    arrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8)))
    mock.due["/a"] = { due: true, reason: "changed" } // 片付いていない確認の日時は CLI が送らない
    reArrive("/a")
    await waitFor(() => expect(mock.autoPatrols.filter(run => run.options.projectDir === "/a")).toHaveLength(1))
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8))
    const run = mock.autoPatrols.find(run => run.options.projectDir === "/a")!
    const [dues, reads] = [mock.dueCalls.length, mock.reads.length]
    act(() => run.options.onResult(dobermanPatrolAllResult({ outcome: "done", checked_at: at(10) })))
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(10))
    act(() => { run.options.onClose() })
    await act(async () => {})
    expect(mock.dueCalls).toHaveLength(dues)
    expect(mock.reads.length - reads).toBeLessThanOrEqual(1) // 整備の後の読み直し（#237）だけ。日時のための取得は無い
    expect(mock.log).toContain(`[doberman-auto-patrol] finished outcome=done checked_at=${at(10)} project=/a`)
  })

  it("レビュー: ほかのプロセスが整備中（running）で日時が送られなければ、前回の日時のまま", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet", checkedAt: at(8) }
    mount()
    arrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8)))
    mock.due["/a"] = { due: false, reason: "running" }
    reArrive("/a")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=running checked_at=- check_id=- last=none project=/a"))
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8))
  })

  it.each(["unfinished", "error", "stop"] as const)("AC-5: 終わり方が %s なら日時を進めない", async (end) => {
    mock.due["/a"] = { due: false, reason: "not_yet", checkedAt: at(8) }
    mount()
    arrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8)))
    mock.due["/a"] = { due: true, reason: "changed" } // 片付いていない確認の日時は CLI が送らない
    mock.due["/b"] = { due: false, reason: "not_yet", checkedAt: null }
    reArrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    const run = mock.autoPatrols[0]
    if (end === "unfinished") act(() => { run.options.onResult(dobermanPatrolAllResult({ outcome: "unfinished" })); run.options.onClose() })
    if (end === "error") act(() => { run.options.onError(new Error("spawn failed")) })
    if (end === "stop") { act(() => doberman().stopAutoPatrol("/a")); act(() => { run.options.onClose() }) }
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8))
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

  it("AC-2: 連打・自動整備中は重ねない。遅れて届く時期の答えでも自動整備を重ねない（手動は --all だけ、#236）", async () => {
    mount()
    act(() => { doberman().startManualPatrol("/a"); doberman().startManualPatrol("/a") })
    expect(manualRuns()).toHaveLength(1)
    expect(mock.log).toContain("[doberman-auto-patrol] manual skipped=busy project=/a")
    // 対象別の整備の入口は Provider に無い（#236）
    expect("startPatrol" in doberman()).toBe(false)
    finishWith({ outcome: "done", targets: {} })
    // 自動整備中
    arrive("/c")
    await waitFor(() => expect(mock.autoPatrols.filter(run => run.options.projectDir === "/c")).toHaveLength(1))
    act(() => doberman().startManualPatrol("/c"))
    expect(manualRuns()).toHaveLength(1)
    // 時期を尋ねている間に押し、答えが後から届く
    let open = () => {}
    mock.dueGate = new Promise(resolve => { open = resolve })
    arrive("/d")
    await waitFor(() => expect(mock.dueCalls).toContain("/d"))
    act(() => doberman().startManualPatrol("/d"))
    await act(async () => { open() })
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due skipped=busy project=/d"))
    expect(mock.autoPatrols.filter(run => run.options.projectDir === "/d").map(run => run.options.manual)).toEqual([true])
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
    expect(doberman().lastPatrols["/a"]).toEqual(result
      ? { run: dobermanPatrolAllResult(result).run }
      : { ended: { status: "failed", error: "closed_without_result" } })
    expect(doberman().manualPatrolBusy["/a"]).toBeUndefined()
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(mock.log.some(line => line.startsWith(`[doberman-auto-patrol] finished trigger=manual status=${status} `))).toBe(true)
    act(() => doberman().startManualPatrol("/a"))
    expect(manualRuns()).toHaveLength(2)
  })

  it("AC-3・#235: ほかの整備と重なって始まらなければ、直近の結果を残して知らせを出し、次に押すと知らせを消す", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    finishWith({ outcome: "done", run_id: "r", targets: { minutes: { state: "done" } } })
    await waitFor(() => expect(doberman().lastPatrols["/a"]?.run?.run_id).toBe("r"))
    act(() => doberman().startManualPatrol("/a"))
    act(() => { manualRuns()[1].options.onResult(dobermanPatrolAllResult({ outcome: "done", reason: "running" })); manualRuns()[1].options.onClose() })
    await waitFor(() => expect(doberman().manualPatrolBusy["/a"]).toBe(true))
    expect(doberman().lastPatrols["/a"]?.run?.run_id).toBe("r")
    expect(mock.log.some(line => line.startsWith("[doberman-auto-patrol] finished trigger=manual status=busy "))).toBe(true)
    act(() => doberman().startManualPatrol("/a"))
    expect(manualRuns()).toHaveLength(3)
    expect(doberman().manualPatrolBusy["/a"]).toBeUndefined()
  })

  it("AC-2・#236: 自動整備が動いている間に押しても受け付けず、前回の重なりの知らせも消さない", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    act(() => { manualRuns()[0].options.onResult(dobermanPatrolAllResult({ outcome: "done", reason: "running" })); manualRuns()[0].options.onClose() })
    await waitFor(() => expect(doberman().manualPatrolBusy["/a"]).toBe(true))
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols.filter(run => !run.options.manual)).toHaveLength(1))
    act(() => doberman().startManualPatrol("/a"))
    expect(manualRuns()).toHaveLength(1)
    expect(mock.log).toContain("[doberman-auto-patrol] manual skipped=busy project=/a")
    expect(doberman().manualPatrolBusy["/a"]).toBe(true)
  })

  it("AC-3: 起動に失敗したら失敗として理由を残す", async () => {
    mount()
    act(() => doberman().startManualPatrol("/a"))
    act(() => manualRuns()[0].options.onError(new Error("spawn failed")))
    await waitFor(() => expect(doberman().lastPatrols["/a"]).toEqual({ ended: { status: "failed", error: "spawn failed" } }))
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
