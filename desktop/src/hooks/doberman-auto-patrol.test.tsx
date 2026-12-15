// @vitest-environment jsdom
// 自動整備（#3489）: プロジェクトへの到達だけで CLI に時期を尋ね、時期なら 1 つ起動する。判断は CLI が持つ。
// 本物の WorkspaceFocusProvider と DobermanChatProvider に載せ、CLI の helper と applog だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useDobermanChat, type DobermanChatContextType } from "@/hooks/useDobermanChat"
import { useWorkspaceFocus, type WorkspaceFocusContextType } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"

type DueAnswer = { due: boolean; reason: string; checkedAt?: string | null }
type AutoPatrolHandlers = { projectDir: string; onResult: (outcome: string, checkedAt?: string | null) => void; onClose: () => void; onError: (e: unknown) => void }
const mock = vi.hoisted(() => ({
  due: {} as Record<string, DueAnswer | Error | Promise<DueAnswer>>,
  dueCalls: [] as string[],
  autoPatrols: [] as { options: AutoPatrolHandlers; cancel: ReturnType<typeof vi.fn> }[],
  patrols: [] as { projectDir: string; onClose: () => void }[],
  stopped: [] as string[],
  log: [] as string[],
  sniffs: [] as string[],
  status: { unreviewed: [] } as { unreviewed: string[] },
}))
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => [] }))
vi.mock("@/hooks/useListenSession", () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock("@/hooks/useMinutesJob", () => ({ useMinutesJob: () => ({ results: {} }) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: async (line: string) => { mock.log.push(line) } }))
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  runDobermanSniff: async ({ projectDir }: { projectDir: string }) => { mock.sniffs.push(projectDir); return structuredClone(mock.status) },
  runDobermanListChats: async () => ({ conversations: [], invalid: [] }),
  runDobermanPatrolDue: async ({ projectDir }: { projectDir: string }) => {
    mock.dueCalls.push(projectDir)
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
  runDobermanPatrol: (options: { projectDir: string; onClose: () => void }) => {
    mock.patrols.push(options)
    return { cancel: vi.fn() }
  },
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
  mock.dueCalls = []
  mock.autoPatrols = []
  mock.patrols = []
  mock.stopped = []
  mock.log = []
  mock.sniffs = []
  mock.status = { unreviewed: [] }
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
    act(() => { mock.autoPatrols[0].options.onResult("done"); mock.autoPatrols[0].options.onClose() })
    expect(doberman().autoPatrols["/a"]).toBeUndefined()
    expect(mock.log).toEqual(expect.arrayContaining([
      "[doberman-auto-patrol] arrived project=/a",
      "[doberman-auto-patrol] due due=true reason=first checked_at=- project=/a",
      "[doberman-auto-patrol] started project=/a",
      "[doberman-auto-patrol] finished outcome=done checked_at=- project=/a",
    ]))
  })

  it("#221 AC-4: Doberman を開かずに着いても自動整備が走り、終わったら件数を取り直して案件ごとに保持する", async () => {
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    const before = mock.sniffs.length
    mock.status = { unreviewed: ["1_Communication/Minutes/after.md"] }
    act(() => { mock.autoPatrols[0].options.onResult("done"); mock.autoPatrols[0].options.onClose() })
    await waitFor(() => expect(doberman().minutes["/a"]?.unreviewed).toEqual(["1_Communication/Minutes/after.md"]))
    expect(mock.sniffs.slice(before)).toEqual(["/a"])
  })

  it("時期でなければ起動しない。判断は CLI の due だけで、理由は applog に残すだけ", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet" }
    mount()
    arrive("/a")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=not_yet checked_at=- project=/a"))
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
    act(() => doberman().startPatrol("/a", "minutes"))
    arrive("/a")
    await act(async () => {})
    expect(mock.dueCalls).toEqual([])
    expect(mock.autoPatrols).toHaveLength(0)
    act(() => mock.patrols[0].onClose())
    arrive("/b")
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    act(() => doberman().startPatrol("/b", "work"))
    expect(mock.patrols).toHaveLength(1)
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
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.failed).toContain("spawn failed"))
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(9))
    mock.due["/a"] = { due: false, reason: "recently_checked", checkedAt: at(9) }
    reArrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.failed).toBeUndefined())
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(9))
  })

  it("AC-5: 変更ありなら実行中は前回の日時のまま、成功の知らせで確認した日時に替える。--due・sniff は増やさない", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet", checkedAt: at(8) }
    mount()
    arrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8)))
    mock.due["/a"] = { due: true, reason: "changed" } // 片付いていない確認の日時は CLI が送らない
    reArrive("/a")
    await waitFor(() => expect(mock.autoPatrols.filter(run => run.options.projectDir === "/a")).toHaveLength(1))
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8))
    const run = mock.autoPatrols.find(run => run.options.projectDir === "/a")!
    const [dues, sniffs] = [mock.dueCalls.length, mock.sniffs.length]
    act(() => run.options.onResult("done", at(10)))
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(10))
    act(() => { run.options.onClose() })
    await act(async () => {})
    expect(mock.dueCalls).toHaveLength(dues)
    expect(mock.sniffs.length - sniffs).toBeLessThanOrEqual(1) // 整備の後の数え直し（#221）だけ。日時のための取得は無い
    expect(mock.log).toContain(`[doberman-auto-patrol] finished outcome=done checked_at=${at(10)} project=/a`)
  })

  it("レビュー: ほかのプロセスが整備中（running）で日時が送られなければ、前回の日時のまま", async () => {
    mock.due["/a"] = { due: false, reason: "not_yet", checkedAt: at(8) }
    mount()
    arrive("/a")
    await waitFor(() => expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8)))
    mock.due["/a"] = { due: false, reason: "running" }
    reArrive("/a")
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=running checked_at=- project=/a"))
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
    if (end === "unfinished") act(() => { run.options.onResult("unfinished"); run.options.onClose() })
    if (end === "error") act(() => { run.options.onError(new Error("spawn failed")) })
    if (end === "stop") { act(() => doberman().stopAutoPatrol("/a")); act(() => { run.options.onClose() }) }
    await waitFor(() => expect(doberman().autoPatrols["/a"]).toBeUndefined())
    expect(doberman().patrolChecks["/a"]?.checkedAt).toBe(at(8))
  })
})
