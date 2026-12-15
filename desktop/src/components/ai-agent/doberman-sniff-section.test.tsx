// @vitest-environment jsdom
// 「整備」の欄（#3208）: 手動の入口「今すぐ整備する」（#226・#236）と直近の一括整備の結果（#235）、対象ごとの直らない物・
// 整理ルール・目次、件数の取り直し、英語表示。
// 実行の寿命は DobermanChatProvider が持つので、本物の provider に載せ、CLI の helper だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { useEffect, type ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { useDobermanChat } from "@/hooks/useDobermanChat"
import { applyLanguage } from "@/lib/i18n"
import { dobermanPatrolAllResult } from "@/lib/doberman"
import type {
  DobermanPatrolAllPayload, DobermanPatrolAllResult,
  DobermanDataSniffCounts, DobermanMinutesStatus, DobermanProposalLedger,
  DobermanSniffMaintenance, DobermanSniffTarget, DobermanWorkSniffCounts, DobermanPatrolRun,
} from "@/lib/doberman"
import { DobermanSniffSection } from "./doberman-sniff-section"

type DueAnswer = { due: boolean; reason: string; checkedAt?: string | null; last?: DobermanPatrolRun | null }
/** 手で進める sniff の 1 実行（#3434）。途中経過を流し、完了・失敗させる。 */
type SniffRun = {
  projectDir: string
  onProgress?: (status: DobermanMinutesStatus) => void
  onProposalLedger?: (ledger: DobermanProposalLedger | undefined) => void
  resolve: (status: DobermanMinutesStatus) => void
  reject: (error: Error) => void
}
const mock = vi.hoisted(() => ({
  status: { unreviewed: [] } as DobermanMinutesStatus,
  statusCalls: 0,
  maintenanceInitTargets: [] as DobermanSniffTarget[][],
  /** true なら sniff はすぐ返さず、sniffRuns に積む。 */
  manual: false,
  sniffRuns: [] as SniffRun[],
  autoPatrols: [] as { onClose: () => void; cancel: ReturnType<typeof vi.fn>; manual?: boolean; onResult: (result: DobermanPatrolAllResult) => void }[],
  log: [] as string[],
  due: { due: true, reason: "first" } as DueAnswer | Error | Promise<DueAnswer | Error>,
  /** 案件ごとの答え（#235 AC-5。無ければ due）。 */
  dueFor: {} as Record<string, DueAnswer | Error | Promise<DueAnswer | Error>>,
  dueCalls: [] as string[],
  /** 停止の記録（`--stopped`）の答え（#235 AC-4）。Error なら記録の失敗。 */
  stopRecorded: true as boolean | Error,
}))
vi.mock("@/lib/app-log", () => ({ appendAppLog: async (line: string) => { mock.log.push(line) } }))
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => [] }))
vi.mock("@/hooks/useListenSession", () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock("@/hooks/useMinutesJob", () => ({ useMinutesJob: () => ({ results: {} }) }))
vi.mock("@/components/markdown-preview-dialog", () => ({ MarkdownPreviewDialog: ({ relPath }: { relPath: string }) => <div role="dialog" aria-label={relPath} /> }))
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  runDobermanSniff: async (options: Pick<SniffRun, "projectDir" | "onProgress" | "onProposalLedger">) => {
    mock.statusCalls++
    if (!mock.manual) return structuredClone(mock.status)
    const { projectDir, onProgress, onProposalLedger } = options
    return new Promise<DobermanMinutesStatus>((resolve, reject) => mock.sniffRuns.push({ projectDir, onProgress, onProposalLedger, resolve, reject }))
  },
  runDobermanListChats: async () => ({ conversations: [], invalid: [] }),
  runDobermanPatrolDue: async ({ projectDir }: { projectDir: string }) => {
    mock.dueCalls.push(projectDir)
    const answer = await (mock.dueFor[projectDir] ?? mock.due)
    if (answer instanceof Error) throw answer
    return answer
  },
  runDobermanAutoPatrol: (options: { onClose: () => void; manual?: boolean; onResult: (result: DobermanPatrolAllResult) => void }) => {
    const cancel = vi.fn()
    mock.autoPatrols.push({ onClose: options.onClose, cancel, manual: options.manual, onResult: options.onResult })
    return { cancel }
  },
  runDobermanPatrolStopped: async () => {
    if (mock.stopRecorded instanceof Error) throw mock.stopRecorded
    return mock.stopRecorded
  },
  runDobermanMaintenanceInitPlan: (options: { targets: DobermanSniffTarget[] }) => {
    mock.maintenanceInitTargets.push(options.targets)
    return new Promise(() => {})
  },
}))

const counts = (incomplete: number, index: "current" | "stale" = "stale", movable = 0) =>
  ({ unreviewed: [], sniff: { minutes: { incomplete, absent: incomplete, complete: 1, tagged: 1, mismatched: 0, unreadable: 0, index, movable } } }) satisfies DobermanMinutesStatus

/** 標準の整理ルールが置かれている対象の要約（#9。無ければ「整理ルール」の行が出る）。 */
const standardRules = (target: string): DobermanSniffMaintenance =>
  ({ path: `.doggies/maintenance/${target}/MAINTENANCE.md`, outcome: "loaded", organize: "month", folders: [], reason: null, keyword: null, location: null })

function Harness() {
  const { refreshMinutes } = useDobermanChat()
  useEffect(() => refreshMinutes("/project"), [refreshMinutes])
  return <DobermanSniffSection projectDir="/project" />
}
const mount = () => render(<DobermanChatProvider><Harness /></DobermanChatProvider>)

beforeEach(() => {
  mock.due = { due: true, reason: "first" }
  mock.dueFor = {}
  mock.dueCalls = []
  mock.stopRecorded = true
  mock.status = counts(3, "stale", 3)
  mock.statusCalls = 0
  mock.maintenanceInitTargets = []
  mock.manual = false
  mock.sniffRuns = []
  mock.autoPatrols = []
  mock.log = []
  applyLanguage("ja")
})
afterEach(() => {
  cleanup()
  applyLanguage("ja")
})

describe("整備の欄（#3208）。手動の入口は「今すぐ整備する」1 つ（#236）", () => {
  // 未整備のある議事録・作業・データ（移す予定・振り分け待ち・LLM で補うものを含む）。
  const busyProject = (): DobermanMinutesStatus => ({ unreviewed: [], sniff: {
    minutes: { ...counts(3, "stale", 3).sniff.minutes, bury: { layout: "maintenance", judge: { remaining: 2 } } },
    work: { incomplete: 3, absent: 3, complete: 2, tagged: 2, mismatched: 0, unreadable: 0, index: "stale", movable: 2 },
    data: { incomplete: 2, absent: 2, complete: 1, tagged: 1, mismatched: 0, unreadable: 0, index: "stale" },
  } })

  it.each([
    ["複数の対象に未整備がある案件", busyProject],
    ["整備済みの案件", () => ({ unreviewed: [], sniff: { minutes: { ...counts(0, "current").sniff.minutes, maintenance: standardRules("minutes") } } }) as DobermanMinutesStatus],
  ])("#236 AC-1: %sでも手動の起動は「今すぐ整備する」1 つで、対象別の「整備する」・件数の選択・対象ごとの案内を出さない", async (_name, status) => {
    mock.status = status()
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    const section = screen.getByRole("region", { name: "整備" })
    // 起動の操作は「今すぐ整備する」だけ（キーコンテクスト・整理ルールの操作は起動ではない）。
    expect(within(section).getAllByRole("button").map(button => button.textContent).filter(text => /整備/.test(text ?? ""))).toEqual(["今すぐ整備する"])
    expect(screen.queryByRole("button", { name: "整備する" })).toBeNull()
    expect(screen.queryByRole("group", { name: "1 回の件数" })).toBeNull()
    expect(screen.queryByText(/最大 \d+ 件/)).toBeNull()
    expect(screen.queryByText(/目次を作り直します/)).toBeNull()
    // 押す前に、対象・AI の利用・ファイルの移動を読める。
    expect(screen.getByText("議事録・作業・データをまとめて整備します。AI を使い、整理ルールに従ってファイルを移動することがあります。")).toBeTruthy()
  })

  it("#236 AC-1: 未整備があるだけの対象には行を出さない（整備は「今すぐ整備する」がまとめて行う）", async () => {
    mock.status = { ...busyProject(), sniff: Object.fromEntries(Object.entries(busyProject().sniff!).map(([target, value]) =>
      [target, { ...value, maintenance: standardRules(target) }])) }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(rowNames()).toEqual(["まとめて整備"])
  })

  it("AC-6: 未整備が無く目次も最新で、整理ルールもあれば、対象の行を出さない（「今すぐ整備する」だけが残る、#226）", async () => {
    mock.status = { unreviewed: [], sniff: { minutes: { ...counts(0, "current").sniff.minutes, maintenance: standardRules("minutes") } } }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(rowNames()).toEqual(["まとめて整備"])
  })

  it("数えられなかった対象は行を出さず、整備は押せない。数えられなかったことも出さない（#235）", async () => {
    mock.status = { unreviewed: [], sniff: { minutes: { error: "PermissionError" } } }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(screen.queryByText(/PermissionError/)).toBeNull()
    expect(screen.queryByRole("button", { name: "整備する" })).toBeNull()
    expect(rowNames()).toEqual(["まとめて整備"])
  })

})

// 作業とデータの行（#3250）。件数の形と結果の形は対象ごとに違う（CLI の work_tags.py・data_tags.py が正本）。
const tidyMinutes = { incomplete: 0, absent: 0, complete: 1, tagged: 1, mismatched: 0, unreadable: 0, index: "current" as const, movable: 0 }
const workCounts = (over: Partial<DobermanWorkSniffCounts> = {}): DobermanWorkSniffCounts =>
  ({ incomplete: 3, absent: 3, complete: 2, tagged: 2, mismatched: 0, unreadable: 0, index: "stale", ...over })
const dataCounts = (over: Partial<DobermanDataSniffCounts> = {}): DobermanDataSniffCounts =>
  ({ incomplete: 2, absent: 2, complete: 1, tagged: 1, mismatched: 0, unreadable: 0, index: "stale", ...over })

/** プロジェクトに到達して自動整備（#3489）を始めさせる。 */
function Arrive() {
  const { selectProject } = useWorkspaceFocus()
  useEffect(() => selectProject("/project"), [selectProject])
  return null
}

describe("自動整備の間の整備の欄（#3489）", () => {
  it("AC-8: 自動整備中であることと停止を出し、手動の整備は押せない。停止はプロセスを落とす", async () => {
    render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
    expect(await screen.findByText("自動で整備しています")).toBeTruthy()
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole("button", { name: "停止" }))
    expect(mock.autoPatrols[0].cancel).toHaveBeenCalledTimes(1)
    expect(screen.getByRole("button", { name: "停止中…" })).toBeTruthy()
    await act(async () => { mock.autoPatrols[0].onClose() })
    expect(screen.queryByText("自動で整備しています")).toBeNull()
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(false)
  })
})

describe("整備の欄の作業とデータの行（#3250）", () => {
  it("AC-7: 人が書いた目次だけの作業、目次が最新で未整備の無いデータでは、行を出さない", async () => {
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...tidyMinutes, maintenance: standardRules("minutes") },
      work: { ...workCounts({ incomplete: 0, index: "unmarked" }), maintenance: standardRules("work") },
      data: { ...dataCounts({ incomplete: 0, index: "current" }), maintenance: standardRules("data") },
    } }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(rowNames()).toEqual(["まとめて整備"])
  })

  it("数えられなかった対象は行を出さず、ほかの行は影響を受けない（#235）", async () => {
    mock.status = { unreviewed: [], sniff: { minutes: tidyMinutes, work: { error: "PermissionError" }, data: dataCounts() },
      indexes: [{ target: "data", pages: [".doggies/index/data/ALL_INDEX.md"] }] }
    mount()
    const row = await screen.findByRole("listitem", { name: "データ" })
    expect(within(row).getByRole("button", { name: "目次を開く" })).toBeTruthy()
    expect(screen.queryByRole("listitem", { name: "作業" })).toBeNull()
    expect(screen.queryByText(/PermissionError/)).toBeNull()
  })
})

// 件数を確定した分から受け取るのは provider の仕事（#3434）。整備欄は数えている途中・数えられなかったことを出さない（#235）。
describe("件数を確定した分から受け取る（#3434）", () => {
  const unreviewed = [{ path: "1_Communication/Minutes/a.md", kind: "new" as const }]
  /** 未反映の議事録の件数と、議事録のタグの欠けた件数を読む。 */
  function Probe() {
    const status = useDobermanChat().minutes["/project"]
    const minutes = status?.sniff?.minutes
    return <>
      <p data-testid="unreviewed">{status?.unreviewed.length ?? "none"}</p>
      <p data-testid="incomplete">{minutes && "incomplete" in minutes ? minutes.incomplete : "none"}</p>
    </>
  }
  function Refresh() {
    const { refreshMinutes } = useDobermanChat()
    return <button onClick={() => refreshMinutes("/project")}>refresh</button>
  }
  const mountManual = async () => {
    mock.manual = true
    render(<DobermanChatProvider><Harness /><Probe /><Refresh /></DobermanChatProvider>)
    await waitFor(() => expect(mock.sniffRuns).toHaveLength(1))
    return mock.sniffRuns[0]
  }
  const refresh = async () => {
    const before = mock.sniffRuns.length
    fireEvent.click(screen.getByRole("button", { name: "refresh" }))
    await waitFor(() => expect(mock.sniffRuns).toHaveLength(before + 1))
    return mock.sniffRuns[before]
  }
  const incomplete = () => screen.getByTestId("incomplete").textContent

  it("AC-1・#235 AC-1: 途中経過は受け取るが、整備欄には確認中・未整備なしを出さない", async () => {
    const run = await mountManual()
    act(() => run.onProgress!({ unreviewed, sniff: {}, pending: ["minutes", "work", "data"] }))
    expect(screen.getByTestId("unreviewed").textContent).toBe("1")
    expect(rowNames()).toEqual(["まとめて整備"])
    act(() => run.onProgress!({ unreviewed, sniff: { minutes: counts(2).sniff.minutes }, pending: ["work", "data"] }))
    expect(incomplete()).toBe("2")
    expect(screen.queryByText("確認中…")).toBeNull()
    expect(screen.queryByText("未整備はありません")).toBeNull()
    expect(screen.queryByText(/タグの無い・欠けている議事録/)).toBeNull()
  })

  it("AC-3: 取り直しの実行が始まった後に旧実行の途中経過が遅れて届いても、今の値に混ざらない（#209 で先行実行の終了を待つ）", async () => {
    const old = await mountManual()
    fireEvent.click(screen.getByRole("button", { name: "refresh" }))
    expect(mock.sniffRuns).toHaveLength(1)
    await act(async () => old.resolve({ unreviewed, sniff: { minutes: counts(9).sniff.minutes } }))
    await waitFor(() => expect(mock.sniffRuns).toHaveLength(2))
    const now = mock.sniffRuns[1]
    act(() => now.onProgress!({ unreviewed: [], sniff: {}, pending: ["minutes", "work", "data"] }))
    act(() => old.onProgress!({ unreviewed, sniff: { minutes: counts(9).sniff.minutes }, pending: ["work", "data"] }))
    expect(screen.getByTestId("unreviewed").textContent).toBe("0")
    expect(incomplete()).toBe("none")
    await act(async () => now.resolve(counts(1)))
    expect(incomplete()).toBe("1")
  })

  it("AC-3: 旧実行が失敗した後に取り直しが成功すれば、今の結果に失敗を付けない", async () => {
    const old = await mountManual()
    fireEvent.click(screen.getByRole("button", { name: "refresh" }))
    await act(async () => old.reject(new Error("late failure")))
    await waitFor(() => expect(mock.sniffRuns).toHaveLength(2))
    await act(async () => mock.sniffRuns[1].resolve(counts(1)))
    act(() => old.onProgress!({ unreviewed, sniff: { minutes: counts(9).sniff.minutes }, pending: ["work", "data"] }))
    expect(incomplete()).toBe("1")
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("#235 AC-1: 数え終えられなかった・数え直せなかったことは整備欄に出さず、前回の値は残す", async () => {
    const first = await mountManual()
    await act(async () => first.resolve(counts(4)))
    const again = await refresh()
    await act(async () => again.reject(new Error("spawn failed")))
    expect(incomplete()).toBe("4")
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByText(/spawn failed/)).toBeNull()
  })
})

describe("同じ案件の数え直しを重ねない（#209）", () => {
  const unreviewed = [{ path: "1_Communication/Minutes/a.md", kind: "new" as const }]
  const waiting = (chatKey: string): DobermanProposalLedger => ({ waiting: [{ kind: "proposal", chat_key: chatKey, consent: "apply" }], checkFailed: false })
  function Probe() {
    const { minutes, proposalStatus, refreshMinutes } = useDobermanChat()
    const proposal = proposalStatus["/project"]
    return <>
      <p data-testid="unreviewed">{minutes["/project"]?.unreviewed.length ?? "none"}</p>
      <p data-testid="incomplete">{(() => { const value = minutes["/project"]?.sniff?.minutes; return value && "incomplete" in value ? value.incomplete : "none" })()}</p>
      <p data-testid="sniff-failed">{minutes["/project"]?.failed?.reason ?? "none"}</p>
      <p data-testid="proposal">{proposal ? `${proposal.status}${"chatKey" in proposal ? `:${proposal.chatKey}` : ""}` : "none"}</p>
      <button onClick={() => refreshMinutes("/project")}>refresh</button>
      <button onClick={() => refreshMinutes("/project-b")}>refresh-b</button>
    </>
  }
  const mountManual = async () => {
    mock.manual = true
    render(<DobermanChatProvider><Harness /><Probe /></DobermanChatProvider>)
    await waitFor(() => expect(mock.sniffRuns).toHaveLength(1))
    return mock.sniffRuns[0]
  }
  const request = (times = 1, name = "refresh") => { for (let i = 0; i < times; i++) fireEvent.click(screen.getByRole("button", { name })) }
  const settle = (run: SniffRun, outcome: DobermanMinutesStatus | Error) =>
    act(async () => outcome instanceof Error ? run.reject(outcome) : run.resolve(outcome))
  /** n 本目が始まるのを待って返す。 */
  const nth = async (n: number) => {
    await waitFor(() => expect(mock.sniffRuns).toHaveLength(n))
    return mock.sniffRuns[n - 1]
  }
  const sniffLog = () => mock.log.filter(line => line.startsWith("[doberman-sniff]"))
  /** 受け取った議事録のタグの欠けた件数（整備欄は件数を出さないので、provider の値を読む、#235）。 */
  const shown = (n: number) => expect(screen.getByTestId("incomplete").textContent).toBe(String(n))

  it("AC-1・AC-6: 数え直しの途中に 3 回頼まれても同時には 1 本で、終わった後に 1 回だけ取り直す。判断は applog に残る", async () => {
    const first = await mountManual()
    request(3)
    expect(mock.sniffRuns).toHaveLength(1)
    await settle(first, counts(2))
    const rerun = await nth(2)
    await settle(rerun, counts(1))
    await act(async () => {})
    expect(mock.sniffRuns).toHaveLength(2)
    shown(1)
    expect(sniffLog()).toEqual([
      "[doberman-sniff] started seq=1 project=/project",
      "[doberman-sniff] coalesced seq=2 running_from=1 rerun_from=2 project=/project",
      "[doberman-sniff] coalesced seq=3 running_from=1 rerun_from=2 project=/project",
      "[doberman-sniff] coalesced seq=4 running_from=1 rerun_from=2 project=/project",
      expect.stringMatching(/^\[doberman-sniff\] completed from=1 duration_ms=\d+ project=\/project$/),
      "[doberman-sniff] rerun from=2 project=/project",
      expect.stringMatching(/^\[doberman-sniff\] completed from=2 duration_ms=\d+ project=\/project$/),
    ])
  })

  it("AC-5: 動いていなければ、頼むたびに数え直す", async () => {
    const first = await mountManual()
    await settle(first, counts(2))
    for (let n = 2; n <= 4; n++) {
      request()
      await settle(await nth(n), counts(n))
      shown(n)
    }
    expect(sniffLog().filter(line => line.includes(" coalesced "))).toEqual([])
  })

  it("AC-3: 案件 A の数え直しの途中でも、案件 B はすぐ数え直す", async () => {
    await mountManual()
    request(1, "refresh-b")
    expect(mock.sniffRuns.map(run => run.projectDir)).toEqual(["/project", "/project-b"])
    expect(sniffLog()).toContain("[doberman-sniff] started seq=1 project=/project-b")
  })

  it("AC-4・AC-6: 失敗しても失敗を出し、途中で頼まれていれば 1 回取り直す。頼まれていなければ取り直さない", async () => {
    const first = await mountManual()
    request()
    await settle(first, new Error("spawn failed"))
    expect(screen.getByTestId("sniff-failed").textContent).toContain("spawn failed")
    const rerun = await nth(2)
    await settle(rerun, new Error("closed again"))
    await act(async () => {})
    expect(mock.sniffRuns).toHaveLength(2)
    expect(screen.getByTestId("sniff-failed").textContent).toContain("closed again")
    expect(sniffLog()).toEqual(expect.arrayContaining([
      expect.stringMatching(/^\[doberman-sniff\] failed from=1 duration_ms=\d+ detail=spawn failed project=\/project$/),
      "[doberman-sniff] rerun from=2 project=/project",
      expect.stringMatching(/^\[doberman-sniff\] failed from=2 duration_ms=\d+ detail=closed again project=\/project$/),
    ]))
  })

  it("AC-10・AC-13: 予約後も先行実行の件数・途中経過は出すが、提案は採らない。次の実行が始まった後の旧実行の知らせは何も採らない", async () => {
    const first = await mountManual()
    act(() => first.onProposalLedger!({ waiting: [], checkFailed: false }))
    expect(screen.getByTestId("proposal").textContent).toBe("no_proposal")
    request()
    act(() => first.onProgress!({ unreviewed, sniff: { minutes: counts(4).sniff.minutes }, pending: ["work", "data"] }))
    act(() => first.onProposalLedger!(waiting("resolved")))
    expect(screen.getByTestId("unreviewed").textContent).toBe("1")
    shown(4)
    expect(screen.getByTestId("proposal").textContent).toBe("no_proposal")
    await settle(first, counts(4))
    const rerun = await nth(2)
    act(() => first.onProgress!({ unreviewed: [], sniff: { minutes: counts(8).sniff.minutes }, pending: [] }))
    act(() => first.onProposalLedger!(waiting("late")))
    shown(4)
    expect(screen.getByTestId("proposal").textContent).toBe("no_proposal")
    act(() => rerun.onProposalLedger!(waiting("latest")))
    await settle(rerun, counts(1))
    shown(1)
    expect(screen.getByTestId("proposal").textContent).toBe("reply_pending:latest")
  })

  it.each([["成功", counts(1)], ["失敗", new Error("second failed")]] as const)(
    "AC-12: 2 本目の実行中に何度頼まれても、2 本目が%sした後に 3 本目が 1 回だけ始まる。3 本目に要求が無ければ失敗しても 4 本目は無い",
    async (_label, outcome) => {
      const first = await mountManual()
      request(2)
      await settle(first, counts(2))
      const second = await nth(2)
      request(3)
      expect(mock.sniffRuns).toHaveLength(2)
      await settle(second, outcome)
      const third = await nth(3)
      await settle(third, new Error("third failed"))
      await act(async () => {})
      expect(mock.sniffRuns).toHaveLength(3)
      expect(sniffLog().filter(line => line.includes(" rerun "))).toEqual([
        "[doberman-sniff] rerun from=2 project=/project",
        "[doberman-sniff] rerun from=4 project=/project",
      ])
    })
})

describe("MAINTENANCE.md による振り分けの表示（#3601、#3393 AC-18）", () => {
  const WORK_MAINTENANCE = ".doggies/maintenance/work/MAINTENANCE.md"
  const loaded = (path = WORK_MAINTENANCE) =>
    ({ path, outcome: "loaded" as const, organize: null, folders: ["WS1_営業改革"], reason: null, keyword: null, location: null })
  const rejected = (over: Partial<DobermanSniffMaintenance> = {}): DobermanSniffMaintenance =>
    ({ path: WORK_MAINTENANCE, outcome: "rejected", organize: null, folders: [], reason: "reserved_folder", reserved_folder_name: "_draft", keyword: null, location: "folders.1.name", ...over })
  const tidyWork = (over: Partial<DobermanWorkSniffCounts> = {}) =>
    workCounts({ incomplete: 0, absent: 0, index: "current", movable: 0, ...over })
  const tidyData = (over: Partial<DobermanDataSniffCounts> = {}) => dataCounts({ incomplete: 0, absent: 0, index: "current", ...over })
  const sorting = (remaining: number) => ({ layout: "maintenance" as const, judge: { remaining } })
  const RESERVED = "「_draft」は予約された名前なので、保存先に指定できません。"

  it("AC-1: 拒否されて件数が 0 でも作業の行を出し、理由と場所を出して「整備する」を出さない", async () => {
    mock.status = { unreviewed: [], sniff: { minutes: counts(3).sniff.minutes, work: tidyWork({ index: "skipped", maintenance: rejected() }) } }
    mount()
    const row = await screen.findByRole("listitem", { name: "作業" })
    expect(within(row).getByText("整理ルール（MAINTENANCE.md）を使えないため、この対象を整備できません。")).toBeTruthy()
    expect(within(row).getByText(`${WORK_MAINTENANCE}（${RESERVED}）`)).toBeTruthy()
    expect(within(row).getByText("場所: folders.1.name")).toBeTruthy()
    expect(within(row).getByText("別のフォルダ名は、おすすめ操作の「フォルダの整理のしかたを決める」からドーベルマンに相談できます。")).toBeTruthy()
    expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
    expect(within(row).queryByText("未整備はありません")).toBeNull()
    // 未整備があるだけの議事録には行を出さない（整備は「今すぐ整備する」、#236）
    expect(screen.queryByRole("listitem", { name: "議事録" })).toBeNull()
  })

  it("AC-1: 議事録とデータでも、拒否されたら行を出して「整備する」を出さない", async () => {
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...tidyMinutes, complete: 0, tagged: 0, index: "skipped", maintenance: rejected({ path: "1_Communication/Minutes/MAINTENANCE.md" }) },
      data: tidyData({ index: "skipped", movable: 0, maintenance: rejected({ path: ".doggies/maintenance/data/MAINTENANCE.md", reason: "duplicate_location", location: null }) }),
    } }
    mount()
    const minutes = await screen.findByRole("listitem", { name: "議事録" })
    expect(within(minutes).getByText(`1_Communication/Minutes/MAINTENANCE.md（${RESERVED}）`)).toBeTruthy()
    expect(within(minutes).queryByRole("button", { name: "整備する" })).toBeNull()
    const data = screen.getByRole("listitem", { name: "データ" })
    expect(within(data).getByText(/MAINTENANCE.md が .doggies\/maintenance\/ の下と対象フォルダの直下の 2 か所にあります/)).toBeTruthy()
    expect(within(data).queryByText(/^場所:/)).toBeNull()
    expect(within(data).queryByRole("button", { name: "整備する" })).toBeNull()
  })

  it("AC-2: schema の拒否は organize を含めて説明し、対応の無い名前はそのまま出す", async () => {
    mock.status = { unreviewed: [], sniff: {
      work: tidyWork({ index: "skipped", maintenance: rejected({ reason: "schema", keyword: "additionalProperties", location: "secret" }) }),
      data: tidyData({ index: "skipped", maintenance: rejected({ path: "2_Data/MAINTENANCE.md", reason: "some_new_reason", location: null }) }),
    } }
    mount()
    const work = await screen.findByRole("listitem", { name: "作業" })
    expect(within(work).getByText(`${WORK_MAINTENANCE}（書けないキーがあります。書けるのは organize・folders と、フォルダの name・description だけです）`)).toBeTruthy()
    expect(within(work).getByText("場所: secret")).toBeTruthy()
    expect(within(screen.getByRole("listitem", { name: "データ" })).getByText("2_Data/MAINTENANCE.md（some_new_reason）")).toBeTruthy()
  })

  it("AC-5: データの 1 件ずつのフォルダへの移動（layout が folder）は、今までどおり移す件数では行を出さない", async () => {
    mock.status = { unreviewed: [], sniff: { data: tidyData({ movable: 3, bury: { layout: "folder", judge: { remaining: 0 } } }) } }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBeGreaterThan(0))
    expect(screen.queryByRole("listitem", { name: "データ" })).toBeNull()
  })

  it("AC-7: 英語表示でも、拒否を英語で出す", async () => {
    applyLanguage("en")
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...tidyMinutes, index: "skipped", maintenance: rejected({ path: "1_Communication/Minutes/MAINTENANCE.md", reason: "schema", keyword: "additionalProperties", location: "secret" }) },
      work: tidyWork({ movable: 1, maintenance: loaded(), bury: sorting(1) }),
    } }
    mount()
    const minutes = await screen.findByRole("listitem", { name: "Minutes" })
    expect(within(minutes).getByText("Doberman cannot tidy up these items because it cannot use the organization rules in MAINTENANCE.md.")).toBeTruthy()
    expect(within(minutes).getByText("1_Communication/Minutes/MAINTENANCE.md (It has a key that is not allowed. Only organize, folders, and name and description in each folder are allowed)")).toBeTruthy()
    expect(within(minutes).getByText("Location: secret")).toBeTruthy()
    expect(within(minutes).getByText("Fix MAINTENANCE.md, then reopen this panel.")).toBeTruthy()
  })
})

// 目次を開く（#3608）。場所と枚数は sniff --json の indexes（CLI が正本）をそのまま使う。
const MINUTES_ALL_INDEX = ".doggies/index/minutes/ALL_INDEX.md"
const WORK_INDEX = ".doggies/index/work/ALL_INDEX.md"
const DATA_INDEX = ".doggies/index/data/ALL_INDEX.md"
const tidyWork = workCounts({ incomplete: 0, index: "current" })
const tidyData = dataCounts({ incomplete: 0, index: "current" })
const withPages = (minutes: string[], work: string[], data: string[]): DobermanMinutesStatus => ({
  unreviewed: [],
  sniff: { minutes: tidyMinutes, work: tidyWork, data: tidyData },
  indexes: [{ target: "minutes", pages: minutes }, { target: "work", pages: work }, { target: "data", pages: data }],
})

describe("目次を開く（#3608）", () => {
  it("AC-1: 目次があれば、整備をしていなくても 3 つの対象の行に「目次を開く」があり、押すと目次を表示専用で開く", async () => {
    mock.status = withPages([MINUTES_ALL_INDEX], [WORK_INDEX], [DATA_INDEX])
    mount()
    for (const [label, path] of [["議事録", MINUTES_ALL_INDEX], ["作業", WORK_INDEX], ["データ", DATA_INDEX]]) {
      const row = await screen.findByRole("listitem", { name: label })
      expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
      fireEvent.click(within(row).getByRole("button", { name: "目次を開く" }))
      expect(screen.getByRole("dialog", { name: path })).toBeTruthy()
    }
    expect(mock.autoPatrols).toEqual([])
  })

  it("AC-2: 自動整備が終わると件数を取り直し、手動の整備をしなくても「目次を開く」が出る", async () => {
    mock.status = { unreviewed: [], sniff: { minutes: tidyMinutes, work: tidyWork, data: tidyData } }
    render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
    expect(await screen.findByText("自動で整備しています")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "目次を開く" })).toBeNull()
    mock.status = withPages([MINUTES_ALL_INDEX], [WORK_INDEX], [DATA_INDEX])
    await act(async () => { mock.autoPatrols[0].onClose() })
    await waitFor(() => expect(screen.getAllByRole("button", { name: "目次を開く" })).toHaveLength(3))
    expect(mock.autoPatrols).toHaveLength(1)
  })

  it("AC-3: 目次が無い対象には「目次を開く」を出さない（直らない物で行があっても）", async () => {
    mock.status = { ...withPages([MINUTES_ALL_INDEX], [], []), sniff: { minutes: tidyMinutes, work: workCounts({ mismatched: 1 }), data: tidyData } }
    mount()
    const work = await screen.findByRole("listitem", { name: "作業" })
    expect(within(work).queryByRole("button", { name: "目次を開く" })).toBeNull()
    expect(within(screen.getByRole("listitem", { name: "議事録" })).getByRole("button", { name: "目次を開く" })).toBeTruthy()
    expect(screen.queryByRole("listitem", { name: "データ" })).toBeNull()
  })

  it("AC-3: 古い CLI で pages が無い・数えられなかった対象も、開く操作を出さない", async () => {
    mock.status = { unreviewed: [], sniff: { minutes: tidyMinutes, work: { error: "PermissionError" } } }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(screen.queryByRole("button", { name: /目次を開く/ })).toBeNull()
  })

  it("件数の集計が失敗しても同じ行から既存の目次を開ける（失敗は出さない、#235）", async () => {
    mock.status = { ...withPages([], [WORK_INDEX], []), sniff: { work: { error: "PermissionError" } } }
    mount()
    const row = await screen.findByRole("listitem", { name: "作業" })
    expect(within(row).queryByText(/PermissionError/)).toBeNull()
    fireEvent.click(within(row).getByRole("button", { name: "目次を開く" }))
    expect(screen.getByRole("dialog", { name: WORK_INDEX })).toBeTruthy()
  })

  it("AC-4: 目次は対象ごとに 1 ファイル（#11）。ボタン 1 つで開ける", async () => {
    mock.status = withPages([MINUTES_ALL_INDEX], [], [])
    mount()
    const row = await screen.findByRole("listitem", { name: "議事録" })
    fireEvent.click(within(row).getByRole("button", { name: "目次を開く" }))
    expect(screen.getByRole("dialog", { name: MINUTES_ALL_INDEX })).toBeTruthy()
  })

  it("Issue #113 AC-7: 名前つきの目次（古い CLI が返したもの）は出さず、4 つの目次だけを出す", async () => {
    mock.status = { ...withPages([MINUTES_ALL_INDEX], [], []), indexes: [
      { target: "minutes", pages: [MINUTES_ALL_INDEX] },
      { name: "cost", pages: [".doggies/index/cost_INDEX.md"] },
    ] } as unknown as DobermanMinutesStatus
    mount()
    const row = await screen.findByRole("listitem", { name: "議事録" })
    expect(within(row).getByRole("button", { name: "目次を開く" })).toBeTruthy()
    expect(screen.queryByRole("listitem", { name: "探し方ごとの目次" })).toBeNull()
    expect(screen.queryByRole("button", { name: "cost" })).toBeNull()
  })

  it("目次が無い・読めなかったときは、対象の行を出さない", async () => {
    mock.status = { unreviewed: [], indexes: [] }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBeGreaterThan(0))
    expect(rowNames()).toEqual(["まとめて整備"])
  })

  it("英語の表示: 目次を開くボタンを英語で出す", async () => {
    applyLanguage("en")
    mock.status = withPages([MINUTES_ALL_INDEX], [], [])
    mount()
    expect(await screen.findByRole("button", { name: "Open index" })).toBeTruthy()
    expect(screen.queryByText("Indexes by search pattern")).toBeNull()
  })
})

describe("整理ルールの無い対象と「標準のルールを置く」（#9）", () => {
  const tidyWork = () => workCounts({ incomplete: 0, index: "current", movable: 0 })
  const tidyData = (over: Partial<DobermanDataSniffCounts> = {}) => dataCounts({ incomplete: 0, index: "current", ...over })
  const ROW = { name: "整理ルール" }

  it("AC-8: 整理ルールの無い対象があれば、行と「標準のルールを置く」を出す", async () => {
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...tidyMinutes, maintenance: standardRules("minutes") }, work: tidyWork(), data: tidyData(),
    } }
    mount()
    const row = await screen.findByRole("listitem", ROW)
    expect(within(row).getByText("整理ルールがありません: 作業 / データ")).toBeTruthy()
    expect(within(row).getByRole("button", { name: "標準のルールを置く" })).toBeTruthy()
  })

  it("AC-8: 対象フォルダの無い対象・整理ルールが拒否されている対象・数えられなかった対象は数えない", async () => {
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...tidyMinutes, index: "skipped", maintenance: { ...standardRules("minutes"), outcome: "rejected", reason: "invalid_yaml" } },
      work: { ...workCounts({ incomplete: 0, index: "work_dir_missing" }) },
      data: { error: "boom" } as never,
    } }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    await screen.findByText("整理ルール（MAINTENANCE.md）を使えないため、この対象を整備できません。")
    expect(screen.queryByRole("listitem", ROW)).toBeNull()
  })

  it("AC-8: 3 対象とも整理ルールがあれば行を出さない", async () => {
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...counts(2).sniff.minutes, maintenance: standardRules("minutes") },
      work: { ...tidyWork(), maintenance: standardRules("work") },
      data: { ...tidyData(), maintenance: standardRules("data") },
    } }
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(screen.queryByRole("listitem", ROW)).toBeNull()
  })

  it("AC-9: ボタンで確認のダイアログを開く", async () => {
    mock.status = { unreviewed: [], sniff: { minutes: tidyMinutes, work: { ...tidyWork(), maintenance: standardRules("work") }, data: { ...tidyData(), maintenance: standardRules("data") } } }
    mount()
    fireEvent.click(within(await screen.findByRole("listitem", ROW)).getByRole("button", { name: "標準のルールを置く" }))
    expect(await screen.findByRole("dialog", { name: "標準の整理ルールを置く" })).toBeTruthy()
  })

  it("AC-9: ダイアログが調べる対象は行に出た対象と同じ（対象フォルダの無い対象は足さない）", async () => {
    mock.status = { unreviewed: [], sniff: {
      minutes: tidyMinutes,
      work: { ...tidyWork(), maintenance: standardRules("work") },
      data: tidyData({ index: "data_dir_missing" }),
    } }
    mount()
    const row = await screen.findByRole("listitem", ROW)
    expect(within(row).getByText("整理ルールがありません: 議事録")).toBeTruthy()
    fireEvent.click(within(row).getByRole("button", { name: "標準のルールを置く" }))
    await screen.findByRole("dialog", { name: "標準の整理ルールを置く" })
    await waitFor(() => expect(mock.maintenanceInitTargets).toEqual([["minutes"]]))
  })

  it("英語表示", async () => {
    applyLanguage("en")
    mock.status = { unreviewed: [], sniff: { minutes: tidyMinutes } }
    mount()
    const row = await screen.findByRole("listitem", { name: "Organizing rules" })
    expect(within(row).getByText("No organizing rules: Minutes")).toBeTruthy()
    expect(within(row).getByRole("button", { name: "Add the standard rules" })).toBeTruthy()
  })
})

// Issue #115: 対象ごとの欄の 1 段目（タグの付いた物の件数）。
describe("タグの付いた件数（Issue #115）", () => {
  // 件数は整備欄に出さない（#235。結果は直近の一括整備の記録で示す）。整備では直らない物の見出しだけが残る。
  it("#235 AC-1: タグの付いた件数・欠けた件数は出さず、問題が無ければ問題の見出しも出さない", async () => {
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...tidyMinutes, complete: 7, tagged: 7 }, work: workCounts({ complete: 1, tagged: 1, incomplete: 0, absent: 0, index: "current", maintenance: standardRules("work") }),
      data: dataCounts({ complete: 3, tagged: 4, incomplete: 1, absent: 0 }),
    }, indexes: [{ target: "work", pages: [".doggies/index/work/ALL_INDEX.md"] }, { target: "minutes", pages: [".doggies/index/minutes/ALL_INDEX.md"] }] }
    mount()
    expect(await screen.findByRole("listitem", { name: "作業" })).toBeTruthy()
    // 未整備（データのタグの欠け）があるだけでは行を出さない（#236）
    expect(screen.queryByRole("listitem", { name: "データ" })).toBeNull()
    expect(screen.queryByText(/タグの付いた/)).toBeNull()
    expect(screen.queryByText(/タグの無い・欠けている/)).toBeNull()
    expect(screen.queryByText(/形式の違うタグ|タグを読めないもの|決められないもの|見つからない参照|場所を見る/)).toBeNull()
  })
})

// Issue #94: 整備では直らない物（形の合わないタグ・決められない重複・切れた参照）と、ルーチンの目次。
describe("整備では直らない物とルーチンの目次（Issue #94）", () => {
  const ROUTINE_INDEX = ".doggies/index/routine/ALL_INDEX.md"
  const problems = (over: Partial<DobermanWorkSniffCounts> = {}) => workCounts({
    incomplete: 0, absent: 0, index: "current", movable: 0, maintenance: standardRules("work"),
    mismatched: 1, mismatched_items: [{ path: "3_Work/20261102_古い形/", reasons: ["unknown_key"] }],
    duplicates: [{ id: "work_01", paths: ["3_Work/20261202_元/", "3_Work/20261202_写し/"] }], duplicates_total: 1,
    broken_links: [{ path: "3_Work/20261203_結果/", field: "routine", target: "routine_01" }], broken_links_total: 1,
    ...over,
  })
  const tidy = { minutes: { ...tidyMinutes, maintenance: standardRules("minutes") } }

  /** 見出しのすぐ下の畳んだ一覧（見出しと同じ塊の中の details）。 */
  const listOf = (row: HTMLElement, title: string) => within(row).getByText(title).parentElement!.querySelector("details")

  it("AC-2〜AC-4: 直らない物しか無くても作業の行を出し、件数と付け直し方を出して、場所は畳む。「整備する」は出さない", async () => {
    mock.status = { unreviewed: [], sniff: { ...tidy, work: problems() } }
    mount()
    const row = await screen.findByRole("listitem", { name: "作業" })
    const title = within(row).getByText("形式の違うタグ 1 件（目次に載っていません）")
    // 見出しのすぐ下が直し方で、場所の一覧はその後に閉じて置く（Issue #115）。
    expect(title.nextElementSibling?.textContent).toBe("作業フォルダの TAG.md を直すか消すと、次の整備で付け直します。")
    const list = listOf(row, "形式の違うタグ 1 件（目次に載っていません）")!
    expect(list.open).toBe(false)
    fireEvent.click(within(list).getByText("場所を見る"))
    expect(list.open).toBe(true)
    // 全件が同じ理由なら、理由は一覧の上に 1 回だけで、行は場所だけ。
    expect(within(list).getByText("理由: 今のタグに無い項目があります")).toBeTruthy()
    expect(within(list).getByText("3_Work/20261102_古い形/")).toBeTruthy()
    const duplicates = listOf(row, "同じ ID のタグが複数あり、どれが元か決められないもの 1 組（どれも書き換えません）")!
    expect(duplicates.open).toBe(false)
    expect(within(duplicates).getByText("3_Work/20261202_元/、3_Work/20261202_写し/")).toBeTruthy()
    const broken = listOf(row, "指す先が見つからない参照 1 件")!
    expect(broken.open).toBe(false)
    expect(within(broken).getByText("3_Work/20261203_結果/ の使ったルーチン")).toBeTruthy()
    expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
    expect(screen.queryByText(/整備定義|項目の欠け|退避|議題|古い形のタグ|整備では書き換えません/)).toBeNull()
  })

  it("AC-3: 議事録とデータでは、直す場所の案内が対象ごとに変わる", async () => {
    const mismatched = { mismatched: 1, mismatched_items: [{ path: "x", reasons: ["no_tag"] }] }
    mock.status = { unreviewed: [], sniff: {
      minutes: { ...tidyMinutes, ...mismatched }, data: dataCounts({ incomplete: 0, index: "current", ...mismatched }),
    } }
    mount()
    expect(await within(await screen.findByRole("listitem", { name: "議事録" }))
      .findByText("議事録の先頭のタグ（--- で囲んだ部分）を直すか消すと、次の整備で付け直します。")).toBeTruthy()
    expect(within(screen.getByRole("listitem", { name: "データ" }))
      .getByText("データのフォルダの TAG.md を直すか消すと、次の整備で付け直します。")).toBeTruthy()
  })

  it("一覧に出しきれなかった件数を添え、未知の理由・Property は名前を出さずに汎用の文にする", async () => {
    mock.status = { unreviewed: [], sniff: { ...tidy, work: problems({
      mismatched: 25, mismatched_items: [{ path: "a/", reasons: ["brand_new_reason"] }],
      broken_links: [{ path: "b/", field: "new_field", target: "x_01" }], broken_links_total: 3,
    }) } }
    mount()
    const row = await screen.findByRole("listitem", { name: "作業" })
    expect(within(row).getByText("理由: タグの形が今の決まりに合いません")).toBeTruthy()
    expect(within(row).getByText("a/")).toBeTruthy()
    expect(within(row).getByText("ほか 24 件")).toBeTruthy()
    expect(within(row).getByText("b/ の参照")).toBeTruthy()
    expect(within(row).getByText("ほか 2 件")).toBeTruthy()
    expect(row.textContent).not.toMatch(/brand_new_reason|new_field/)
  })

  it("Issue #115 AC-3: 理由の違う物が混じるときは行ごとに理由を添え、括弧を二重にしない", async () => {
    mock.status = { unreviewed: [], sniff: { ...tidy, work: problems({ mismatched: 2, mismatched_items: [
      { path: "a/", reasons: ["too_large"] }, { path: "b/", reasons: ["duplicate_key", "unknown_key"] },
    ] }) } }
    mount()
    const row = await screen.findByRole("listitem", { name: "作業" })
    expect(within(row).getByText("a/: TAG.md が大きすぎます（256 KiB まで）")).toBeTruthy()
    expect(within(row).getByText("b/: 同じキーが 2 回あります、今のタグに無い項目があります")).toBeTruthy()
    expect(within(row).queryByText(/^理由: /)).toBeNull()
    expect(row.textContent).not.toMatch(/））|（[^）]*（/)
  })

  it("Issue #115: 読めないタグは件数だけを出し、一覧の届かない問題には「場所を見る」を出さない", async () => {
    mock.status = { unreviewed: [], sniff: { ...tidy, work: problems({
      unreadable: 2, mismatched_items: undefined, duplicates: undefined, duplicates_total: 0, broken_links: undefined, broken_links_total: 0,
    }) } }
    mount()
    const row = await screen.findByRole("listitem", { name: "作業" })
    expect(within(row).getByText("タグを読めないもの 2 件")).toBeTruthy()
    expect(within(row).getByText("形式の違うタグ 1 件（目次に載っていません）")).toBeTruthy()
    expect(within(row).queryByText("場所を見る")).toBeNull()
  })

  it("AC-6: ルーチンの目次があればルーチンの行から開け、無ければ行を出さない", async () => {
    mock.status = { unreviewed: [], sniff: tidy, indexes: [{ target: "routine", pages: [ROUTINE_INDEX] }] }
    mount()
    const row = await screen.findByRole("listitem", { name: "ルーチン" })
    expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
    fireEvent.click(within(row).getByRole("button", { name: "目次を開く" }))
    expect(screen.getByRole("dialog", { name: ROUTINE_INDEX })).toBeTruthy()
    cleanup()
    mock.status = { unreviewed: [], sniff: { ...tidy, work: problems() } }
    mount()
    await screen.findByRole("listitem", { name: "作業" })
    expect(screen.queryByRole("listitem", { name: "ルーチン" })).toBeNull()
  })

  it("AC-7: 英語表示では理由・Property・案内が英語になり、名前をそのまま出さない", async () => {
    applyLanguage("en")
    mock.status = { unreviewed: [], sniff: { ...tidy, work: problems() }, indexes: [{ target: "routine", pages: [ROUTINE_INDEX] }] }
    mount()
    const row = await screen.findByRole("listitem", { name: "Work" })
    expect(within(row).getByText("1 tag in a different format (not listed in the index)")).toBeTruthy()
    expect(within(row).getAllByText("Show locations")).toHaveLength(3)
    expect(within(row).getByText("Reason: It has a field the current tag does not have")).toBeTruthy()
    expect(within(row).getByText("Fix or delete the TAG.md in the work folder and the next tidy-up adds it again.")).toBeTruthy()
    expect(within(row).getByText("1 set of tags that share an ID, where the original cannot be determined (none are rewritten)")).toBeTruthy()
    expect(within(row).getByText("3_Work/20261202_元/, 3_Work/20261202_写し/")).toBeTruthy()
    expect(within(row).getByText("1 reference whose target cannot be found")).toBeTruthy()
    expect(within(row).getByText("routine used in 3_Work/20261203_結果/")).toBeTruthy()
    expect(row.textContent).not.toMatch(/unknown_key|routine_01|件|形式の違う|old-format/)
    expect(screen.getByRole("listitem", { name: "Routines" })).toBeTruthy()
  })
})

describe("整備の欄の最終確認日時（#225）", () => {
  const tidy = () => ({ unreviewed: [], sniff: { minutes: { ...counts(0, "current").sniff.minutes, maintenance: standardRules("minutes") } } })
  const mountArrived = () => render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
  const checkedAt = "2026-12-15T10:05:00+09:00"
  const local = new Date(checkedAt).toLocaleString("ja-JP", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })

  it("AC-4: 未整備の対象が無くても欄を残し、最終確認の年月日と時分を端末のローカル時刻で出す", async () => {
    mock.status = tidy()
    mock.due = { due: false, reason: "not_yet", checkedAt }
    mountArrived()
    expect(await screen.findByText(`最終確認: ${local}`)).toBeTruthy()
    expect(local).toMatch(/^\d{4}\/\d{2}\/\d{2} \d{2}:\d{2}$/)
    expect(screen.getByRole("region", { name: "整備" })).toBeTruthy()
  })

  it("AC-2: 記録なしは「未確認」と出す", async () => {
    mock.status = tidy()
    mock.due = { due: false, reason: "not_yet", checkedAt: null }
    mountArrived()
    expect(await screen.findByText("最終確認: 未確認")).toBeTruthy()
  })

  it("AC-2: 取得に失敗したら失敗を示す（同じ問い合わせが運ぶ整備結果の取得の失敗として 1 回だけ、#235）", async () => {
    mock.status = tidy()
    mock.due = new Error("spawn failed")
    mountArrived()
    expect((await screen.findByRole("alert")).textContent).toBe("整備結果の取得に失敗しました（spawn failed）。")
    expect(screen.getAllByRole("alert")).toHaveLength(1)
  })

  it("英語表示では Last checked と出す", async () => {
    mock.status = tidy()
    mock.due = { due: false, reason: "not_yet", checkedAt: null }
    applyLanguage("en")
    try {
      mountArrived()
      expect(await screen.findByText("Last checked: Not checked yet")).toBeTruthy()
    } finally {
      applyLanguage("ja")
    }
  })
})

/** 整備の欄の行の名前（#226 で「まとめて整備」の行は常にある）。 */
function rowNames() {
  return screen.queryAllByRole("listitem").map(item => item.getAttribute("aria-label"))
}

describe("今すぐ整備する（#226）", () => {
  const nothingToDo = () => {
    mock.status = { unreviewed: [], sniff: { minutes: { ...counts(0, "current").sniff.minutes, maintenance: standardRules("minutes") } } }
  }
  const press = async () => fireEvent.click(await screen.findByRole("button", { name: "今すぐ整備する" }))
  const finish = (result: DobermanPatrolAllPayload) => act(() => { mock.autoPatrols[0].onResult(dobermanPatrolAllResult(result)); mock.autoPatrols[0].onClose() })

  it("AC-5: 未整備が無くても対象・AI の利用・ファイルの移動を常に示し、1 回押すと確認なしで全対象の整備を始める", async () => {
    nothingToDo()
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    const row = screen.getByRole("listitem", { name: "まとめて整備" })
    expect(within(row).getByText("議事録・作業・データをまとめて整備します。AI を使い、整理ルールに従ってファイルを移動することがあります。")).toBeTruthy()
    await press()
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(mock.autoPatrols.map(run => run.manual)).toEqual([true])
    expect(screen.getByText("まとめて整備しています")).toBeTruthy()
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole("button", { name: "停止" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("AC-4: 欄を開くだけでは手動の整備を始めない", async () => {
    nothingToDo()
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    await act(async () => {})
    expect(mock.autoPatrols).toEqual([])
  })

  it("AC-3: 完了したら件数を数え直し、終わったことを出す", async () => {
    nothingToDo()
    mount()
    await press()
    const before = mock.statusCalls
    finish({ outcome: "done", reason: null, run_id: "r", targets: { minutes: { state: "done" }, work: { state: "done" }, data: { state: "done" } } })
    // 終わり方は直近の一括整備の結果として出す（自動と同じ表示、#235）。
    expect(within(await screen.findByRole("group", { name: "直近の一括整備" })).getAllByText("完了")).toHaveLength(3)
    await waitFor(() => expect(mock.statusCalls).toBe(before + 1))
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("AC-7: 完了でも残り・拒否のある対象は対象ごとに示し、すべて整備したとは言わない", async () => {
    nothingToDo()
    mount()
    await press()
    finish({ outcome: "done", reason: null, run_id: "r", targets: { minutes: { state: "left", reason: "tried_this_run" }, work: { state: "done" }, data: { state: "rejected" } } })
    const group = await screen.findByRole("group", { name: "直近の一括整備" })
    expect(within(within(group).getByRole("listitem", { name: "議事録" })).getByText("残りがあります")).toBeTruthy()
    expect(within(within(group).getByRole("listitem", { name: "データ" })).getByText("整理ルールを使えないため、整備しませんでした")).toBeTruthy()
    expect(within(group).getAllByText("完了")).toHaveLength(1)
  })

  it.each([
    ["未完了", { outcome: "unfinished", reason: "provider_limit", run_id: "r", targets: { minutes: { state: "done" }, work: { state: "halted" }, data: { state: "pending" } } },
      "この回は最後まで終えられませんでした（provider_limit）。"],
    ["実行中で始めなかった", { outcome: "done", reason: "running" }, "ほかの整備が実行中のため、始めませんでした。"],
  ] as const)("AC-3: %s は成功として出さず、もう一度押せる", async (_name, result, text) => {
    nothingToDo()
    mount()
    await press()
    finish(result)
    expect(await screen.findByText(text)).toBeTruthy()
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("#235 AC-2・AC-4: 直近の結果がある状態で始まらなかったら、結果と始めなかった知らせを両方出し、次に押した後は知らせを残さない", async () => {
    nothingToDo()
    mount()
    const finishAt = (index: number, result: DobermanPatrolAllPayload) => act(() => {
      mock.autoPatrols[index].onResult(dobermanPatrolAllResult(result)); mock.autoPatrols[index].onClose()
    })
    const done = { outcome: "done", reason: null, run_id: "r", targets: { minutes: { state: "done" }, work: { state: "done" }, data: { state: "done" } } } as const
    await press()
    finishAt(0, done)
    await screen.findByRole("group", { name: "直近の一括整備" })
    await press()
    finishAt(1, { outcome: "done", reason: "running" })
    expect(await screen.findByText("ほかの整備が実行中のため、始めませんでした。")).toBeTruthy()
    expect(within(screen.getByRole("group", { name: "直近の一括整備" })).getAllByText("完了")).toHaveLength(3)
    await press()
    expect(screen.queryByText("ほかの整備が実行中のため、始めませんでした。")).toBeNull()
    finishAt(2, { ...done, run_id: "r2" })
    await screen.findByRole("group", { name: "直近の一括整備" })
    expect(screen.queryByText("ほかの整備が実行中のため、始めませんでした。")).toBeNull()
  })

  it("AC-6: 停止したら停止したことを出す", async () => {
    nothingToDo()
    mount()
    await press()
    fireEvent.click(screen.getByRole("button", { name: "停止" }))
    await act(async () => { mock.autoPatrols[0].onClose() })
    expect(await screen.findByText("停止しました。整備済みの分は残ります。対象ごとの結果は、次に案件を開いたときに表示します。")).toBeTruthy()
  })

  it("英語表示では説明とボタンが英語になる", async () => {
    applyLanguage("en")
    nothingToDo()
    mount()
    expect(await screen.findByRole("button", { name: "Tidy up now" })).toBeTruthy()
    expect(screen.getByText("Tidies up minutes, work and data together. Uses AI and may move files according to the tidying rules.")).toBeTruthy()
  })
})

// 直近の一括整備の結果（#235）。到達時の判定の last と終了の知らせの記録を同じ表示で出し、件数の数え直しには依らない。
describe("直近の一括整備の結果（#235）", () => {
  const startedAt = "2026-12-15T10:32:00+09:00"
  // 表示は端末のローカル時刻なので、期待値も同じ形で作る（CI は UTC で動く）。
  const localOf = (at: string) => new Date(at).toLocaleString("ja-JP", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
  const localAt = localOf(startedAt)
  const done = { state: "done" as const, failed: 0, remaining: 0 }
  const runOf = (over: Partial<DobermanPatrolRun> = {}): DobermanPatrolRun => ({
    run_id: "run-1", trigger: "auto", outcome: "done", reason: null, started_at: startedAt, finished_at: "2026-12-15T10:40:00+09:00",
    targets: { minutes: done, work: done, data: { state: "done", failed: 2, remaining: 0 } }, ...over,
  })
  /** 案件を選び直す（同じ案件の選び直しでは尋ねないので、別の案件を経て戻る）。 */
  function Navigator() {
    const { selectProject } = useWorkspaceFocus()
    return <>
      <button onClick={() => selectProject("/project")}>go-project</button>
      <button onClick={() => selectProject("/other")}>go-other</button>
    </>
  }
  const mountArrived = (extra?: ReactNode) => render(<WorkspaceFocusProvider><DobermanChatProvider>
    <Navigator /><Harness />{extra}</DobermanChatProvider></WorkspaceFocusProvider>)
  const go = (name: "go-project" | "go-other") => fireEvent.click(screen.getByRole("button", { name }))
  const arrive = async () => { go("go-project"); await waitFor(() => expect(mock.dueCalls.length).toBeGreaterThan(0)) }
  const reArrive = async () => { const before = mock.dueCalls.length; go("go-other"); go("go-project"); await waitFor(() => expect(mock.dueCalls.length).toBe(before + 2)) }
  const lastGroup = () => screen.findByRole("group", { name: "直近の一括整備" })
  const targetRow = (group: HTMLElement, name: string) => within(group).getByRole("listitem", { name })
  const finishAuto = (payload: DobermanPatrolAllPayload, index = 0) =>
    act(() => { mock.autoPatrols[index].onResult(dobermanPatrolAllResult(payload)); mock.autoPatrols[index].onClose() })
  const notDue = (last: DobermanPatrolRun | null | undefined, checkedAt = "2026-12-15T11:00:00+09:00") => ({ due: false, reason: "not_yet", checkedAt, last })

  it("AC-1: 開き直すと最終実行・自動の区別・対象別の結果と「今すぐ整備する」を出し、未整備の件数と数えている途中は出さない", async () => {
    mock.manual = true  // 件数の数え直しは終わらない（集計待ちのまま）
    mock.due = notDue(runOf())
    mountArrived()
    await arrive()
    const group = await lastGroup()
    expect(within(group).getByText(`最終実行: ${localAt}（自動）`)).toBeTruthy()
    expect(within(targetRow(group, "議事録")).getByText("完了")).toBeTruthy()
    expect(within(targetRow(group, "作業")).getByText("完了")).toBeTruthy()
    expect(within(targetRow(group, "データ")).getByText("一部を整備できませんでした")).toBeTruthy()
    expect(screen.getByRole("button", { name: "今すぐ整備する" })).toBeTruthy()
    expect(screen.queryByText(/タグの無い・欠けている|確認中|未整備はありません|数えられませんでした|数え終えられ/)).toBeNull()
    expect(screen.queryByText(/整備済みです|すべて整備/)).toBeNull()
  })

  it("AC-1: last が null なら「整備記録を確認できません」と出し、未実行とも完了とも言わない", async () => {
    mock.due = notDue(null)
    mountArrived()
    await arrive()
    expect(await screen.findByText("整備記録を確認できません")).toBeTruthy()
    expect(screen.queryByRole("group", { name: "直近の一括整備" })).toBeNull()
    expect(screen.queryByText(/完了|未実行|まだ整備/)).toBeNull()
  })

  it("AC-2: 自動・手動の終了直後と、同じ記録を開いたときに受け取った場合で、同じ結果を出す。後の確認だけでは実行日時は変わらない", async () => {
    // 開いたときに受け取る
    mock.due = notDue(runOf())
    mountArrived()
    await arrive()
    const onArrival = (await lastGroup()).textContent
    cleanup()
    // 自動の終了の知らせで受け取る
    mock.due = { due: true, reason: "changed", last: null }
    mountArrived()
    await arrive()
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    finishAuto({ ...runOf(), checked_at: "2026-12-15T10:40:00+09:00" })
    expect((await lastGroup()).textContent).toBe(onArrival)
    // 手動の終了の知らせ（同じ記録で trigger だけ違う）。結果は 1 つだけで、古い手動の知らせと並べない。
    fireEvent.click(screen.getByRole("button", { name: "今すぐ整備する" }))
    finishAuto(runOf({ trigger: "manual" }), 1)
    await waitFor(async () => expect((await lastGroup()).textContent).toBe(onArrival!.replace("（自動）", "（手動）")))
    expect(screen.getAllByRole("group", { name: "直近の一括整備" })).toHaveLength(1)
    // 後の確認（変更なし）だけでは実行日時を進めない。
    mock.due = notDue(runOf({ trigger: "manual" }), "2026-12-15T12:00:00+09:00")
    await reArrive()
    expect(within(await lastGroup()).getByText(`最終実行: ${localAt}（手動）`)).toBeTruthy()
  })

  it("AC-3: 全体が done でも left・rejected・失敗件数のある対象は、対象と記録された問題を読める。対象外・理由不明・件数不明を成功や 0 件にしない", async () => {
    mock.due = notDue(runOf({ targets: {
      minutes: { state: "left", reason: "tried_this_run", failed: 0, remaining: null },
      data: { state: "rejected", failed: 0, remaining: null },
      work: { state: "done", failed: 3, remaining: 0 },
    } }))
    mountArrived()
    await arrive()
    const group = await lastGroup()
    const minutes = targetRow(group, "議事録")
    expect(within(minutes).getByText("残りがあります")).toBeTruthy()
    expect(within(minutes).getByText("理由: 今回調べられる分は調べ終えましたが、残りがあります")).toBeTruthy()
    expect(within(minutes).getByText("残りの件数は記録されていません")).toBeTruthy()
    expect(within(minutes).getByText("「今すぐ整備する」を押すと、続きから整備します。")).toBeTruthy()
    const data = targetRow(group, "データ")
    expect(within(data).getByText("整理ルールを使えないため、整備しませんでした")).toBeTruthy()
    expect(within(data).getByText("理由は記録されていません")).toBeTruthy()
    expect(within(data).getByText("整理ルール（MAINTENANCE.md）を直してから、「今すぐ整備する」を押してください。")).toBeTruthy()
    const work = targetRow(group, "作業")
    expect(within(work).getByText("一部を整備できませんでした")).toBeTruthy()
    expect(within(work).getByText("記録上の失敗: 3 件（処理の回数で、ファイルの数とは限りません）")).toBeTruthy()
    expect(within(group).queryByText("完了")).toBeNull()
    expect(within(group).getAllByText("詳細を見る")).toHaveLength(3)
    // 記録に無い対象は対象外とし、別の回の結果で埋めない。
    cleanup()
    mock.due = notDue(runOf({ targets: { data: done } }))
    mountArrived()
    await arrive()
    const only = await lastGroup()
    expect(within(targetRow(only, "議事録")).getByText("この回は対象外")).toBeTruthy()
    expect(within(targetRow(only, "作業")).getByText("この回は対象外")).toBeTruthy()
    expect(within(targetRow(only, "データ")).getByText("完了")).toBeTruthy()
  })

  it("AC-4: 実行中は進捗と停止を出して結果を隠し、終わると結果に替わる。記録だけの実行中には停止を出さない", async () => {
    mock.due = { due: true, reason: "changed", last: runOf({ run_id: "old" }) }
    mountArrived()
    await arrive()
    expect(await screen.findByText("自動で整備しています")).toBeTruthy()
    expect(screen.getByRole("button", { name: "停止" })).toBeTruthy()
    expect(screen.queryByRole("group", { name: "直近の一括整備" })).toBeNull()
    finishAuto(runOf({ run_id: "new", started_at: "2026-12-15T13:00:00+09:00" }))
    const group = await lastGroup()
    expect(within(group).getByText(`最終実行: ${localOf("2026-12-15T13:00:00+09:00")}（自動）`)).toBeTruthy()
    expect(screen.queryByRole("button", { name: "停止" })).toBeNull()
    // 台帳が実行中のまま（落ちた・別のプロセス）でも、画面が動かしていない実行には停止を出さない。
    cleanup()
    mock.due = notDue(runOf({ outcome: "running", finished_at: null, targets: { minutes: { state: "running" } } }))
    mountArrived()
    await arrive()
    expect(within(await lastGroup()).getByText("この回は終わりの記録がありません。整備中か、途中で終わった可能性があります。")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "停止" })).toBeNull()
    expect(screen.queryByText("完了")).toBeNull()
  })

  it("AC-4: 未完了は正常完了と分け、問い合わせの失敗と last: null を別の表示にする", async () => {
    mock.due = notDue(runOf({ outcome: "unfinished", reason: "failures_left", targets: { minutes: done, work: { state: "halted", failed: 1, remaining: 4 } } }))
    mountArrived()
    await arrive()
    const group = await lastGroup()
    expect(within(group).getByText("この回は最後まで終えられませんでした（整備できなかったものが残りました）。")).toBeTruthy()
    expect(within(targetRow(group, "作業")).getByText("途中で止まりました")).toBeTruthy()
    expect(within(targetRow(group, "作業")).getByText("記録上の残り: 4 件")).toBeTruthy()
    cleanup()
    mock.due = new Error("spawn failed")
    mountArrived()
    await arrive()
    expect(await screen.findByText("整備結果の取得に失敗しました（spawn failed）。")).toBeTruthy()
    expect(screen.queryByText("整備記録を確認できません")).toBeNull()
  })

  it.each([
    ["自動", false, true, "停止しました。整備済みの分は残ります。対象ごとの結果は、次に案件を開いたときに表示します。"],
    ["自動", false, false, "停止の記録を確認できません。"],
    ["自動", false, new Error("ledger locked"), "停止の記録に失敗しました。"],
    ["手動", true, true, "停止しました。整備済みの分は残ります。対象ごとの結果は、次に案件を開いたときに表示します。"],
    ["手動", true, false, "停止の記録を確認できません。"],
    ["手動", true, new Error("ledger locked"), "停止の記録に失敗しました。"],
  ] as const)("AC-4: %s の整備を終わりの記録なしで止めたら停止の記録の状況を出し、前回の成功を今回の結果として出さない（記録 %#）", async (_name, manual, recorded, text) => {
    mock.stopRecorded = recorded
    mock.due = manual ? notDue(runOf()) : { due: true, reason: "changed", last: runOf() }
    mountArrived()
    await arrive()
    if (manual) {
      await lastGroup()
      fireEvent.click(screen.getByRole("button", { name: "今すぐ整備する" }))
    }
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    fireEvent.click(screen.getByRole("button", { name: "停止" }))
    await act(async () => { mock.autoPatrols[0].onClose() })
    expect(await screen.findByText(text)).toBeTruthy()
    expect(screen.queryByRole("group", { name: "直近の一括整備" })).toBeNull()
    expect(screen.queryByText("完了")).toBeNull()
  })

  it("AC-4: 停止の後に開き直して停止済みの記録を受け取れば、その対象別の結果を出す", async () => {
    mock.due = { due: true, reason: "changed", last: runOf() }
    mountArrived()
    await arrive()
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    fireEvent.click(screen.getByRole("button", { name: "停止" }))
    await act(async () => { mock.autoPatrols[0].onClose() })
    await screen.findByText(/^停止しました。/)
    mock.due = notDue(runOf({ run_id: "stopped", outcome: "stopped_by_user", reason: "user_stop",
      targets: { minutes: done, work: { state: "running", failed: 0, remaining: null } } }))
    await reArrive()
    const group = await lastGroup()
    expect(within(group).getByText("この回は利用者が停止しました。整備済みの分は残ります。")).toBeTruthy()
    expect(within(targetRow(group, "議事録")).getByText("完了")).toBeTruthy()
    expect(within(targetRow(group, "作業")).getByText("整備中のまま、終わりの記録がありません")).toBeTruthy()
    expect(within(targetRow(group, "データ")).getByText("この回は対象外")).toBeTruthy()
    expect(screen.queryByText(/^停止しました。/)).toBeNull()
  })

  it("AC-5: 案件を切り替えても表示が混ざらず、同じ案件の古い答えが遅れて届いても直近の結果を戻さない", async () => {
    let answerOld: (answer: DueAnswer) => void = () => {}
    mock.dueFor["/other"] = notDue(runOf({ run_id: "other", started_at: "2026-12-01T09:00:00+09:00" }))
    mock.dueFor["/project"] = new Promise<DueAnswer>(resolve => { answerOld = resolve })
    mountArrived(<div data-testid="other"><DobermanSniffSection projectDir="/other" /></div>)
    go("go-other")
    go("go-project")
    await waitFor(() => expect(mock.dueCalls).toEqual(["/other", "/project"]))
    // /project の判定を待っている間に手動の整備が終わった（新しい記録）。
    const project = screen.getAllByRole("region", { name: "整備" })[0]
    fireEvent.click(within(project).getByRole("button", { name: "今すぐ整備する" }))
    finishAuto(runOf({ run_id: "new", trigger: "manual", started_at: "2026-12-15T14:00:00+09:00" }))
    const newest = `最終実行: ${localOf("2026-12-15T14:00:00+09:00")}（手動）`
    expect(within(within(project).getByRole("group", { name: "直近の一括整備" })).getByText(newest)).toBeTruthy()
    // 先に尋ねていた判定の答え（古い記録）が遅れて届く。
    await act(async () => answerOld(notDue(runOf({ run_id: "old", started_at: "2026-12-10T09:00:00+09:00" }))))
    expect(within(within(project).getByRole("group", { name: "直近の一括整備" })).getByText(newest)).toBeTruthy()
    expect(mock.log).toContain("[doberman-auto-patrol] last skipped=stale project=/project")
    // 別の案件の欄には、その案件の記録だけ。
    const other = within(screen.getByTestId("other")).getByRole("group", { name: "直近の一括整備" })
    expect(within(other).getByText(`最終実行: ${localOf("2026-12-01T09:00:00+09:00")}（自動）`)).toBeTruthy()
    expect(within(other).queryByText(newest)).toBeNull()
    expect(within(other).queryByText(`最終実行: ${localOf("2026-12-10T09:00:00+09:00")}（自動）`)).toBeNull()
  })

  it("AC-6: 件数の数え直しの結果が無くても一括整備の結果を出し、表示のための呼び出しを増やさない", async () => {
    mock.manual = true  // 数え直しは何も返さない
    mock.due = notDue(null)
    mountArrived()
    await arrive()
    await screen.findByText("整備記録を確認できません")
    fireEvent.click(screen.getByRole("button", { name: "今すぐ整備する" }))
    const [dues, sniffs] = [mock.dueCalls.length, mock.statusCalls]
    finishAuto(runOf({ trigger: "manual" }))
    expect(within(await lastGroup()).getByText(`最終実行: ${localAt}（手動）`)).toBeTruthy()
    await act(async () => {})
    expect(mock.dueCalls.length).toBe(dues)
    // 終わった後の数え直しは既存の 1 回だけ（#4 段階で外す）。表示のための追加はない。
    expect(mock.statusCalls - sniffs).toBeLessThanOrEqual(1)
  })
})
