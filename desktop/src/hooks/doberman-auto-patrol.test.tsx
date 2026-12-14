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

type AutoPatrolHandlers = { projectDir: string; onResult: (outcome: string) => void; onClose: () => void; onError: (e: unknown) => void }
const mock = vi.hoisted(() => ({
  due: {} as Record<string, { due: boolean; reason: string }>,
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
    return mock.due[projectDir] ?? { due: true, reason: "first" }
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
      "[doberman-auto-patrol] due due=true reason=first project=/a",
      "[doberman-auto-patrol] started project=/a",
      "[doberman-auto-patrol] finished outcome=done project=/a",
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
    await waitFor(() => expect(mock.log).toContain("[doberman-auto-patrol] due due=false reason=not_yet project=/a"))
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
