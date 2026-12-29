// @vitest-environment jsdom
// ドーベルマンのホーム（Issue #329: やりたいこと 4 つの見出しと対象 1 行）: 手動の入口「今すぐ整備する」（#226・#236）と
// 直近の一括整備の結果（#235）、対象ごとの直らない物（直近の一括整備の記録、#237）・整理ルール・索引（展開時にだけ読む、
// #321）・索引の作り直し、英語表示。
// 実行の寿命は DobermanChatProvider が持つので、本物の provider に載せ、CLI の helper だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { useEffect, type ReactNode } from "react"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { useDobermanChat } from "@/hooks/useDobermanChat"
import { readObjectPage } from "@/lib/doberman"
import { applyLanguage, translate as uiT } from "@/lib/i18n"
import { dobermanPatrolAllResult } from "@/lib/doberman"
import type {
  DobermanIndexRebuild,
  DobermanContextStatus, DobermanPatrolAllPayload, DobermanPatrolAllResult, DobermanPatrolRun,
  DobermanSniffMaintenance, DobermanSniffTarget, DobermanTagProblems,
} from "@/lib/doberman"
import { DobermanIndexes, DobermanKeyContextNotes, DobermanOrganizeStatus, DobermanPendingRequests } from "./doberman-sniff-section"
import { HomeJob } from "./home-disclosure"

type DueAnswer = { due: boolean; reason: string; last?: DobermanPatrolRun | null }
const mock = vi.hoisted(() => ({
  homeFixture: undefined as unknown as HomeFixture,
  /** 整備欄の読み取り（`doberman context-proposal --status`）を起動した回数。 */
  statusCalls: 0,
  maintenanceInitTargets: [] as DobermanSniffTarget[][],
  /** 索引の作り直しを起動した回数と、その答え（Issue #329・Issue #335）。Error なら CLI を起動できなかった。 */
  rebuildCalls: 0,
  rebuildResults: [] as DobermanIndexRebuild[] | Error,
  /** true なら読み取りは返らない。 */
  manual: false,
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
vi.mock("@/lib/chat-journal", () => ({ loadChats: async () => [] }))
vi.mock("@/lib/doberman", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/doberman")>(),
  readObjectPage: vi.fn(async (_repo: string, _dir: string, target?: string, page = 0) => {
    const offset = page * 50
    const indexes = mock.homeFixture.indexes
    const counts = Object.fromEntries(indexes.filter(index => index.pages.length).map(index => [index.target, index.pages.length]))
    const items = (indexes.find(index => index.target === target)?.pages ?? []).slice(offset, offset + 50)
      .map(path => ({ path, id: path, fields: {} }))
    return { counts, items, reason: null, offset }
  }),
  runDobermanContextStatus: async () => {
    mock.statusCalls++
    if (mock.manual) return new Promise(() => {})
    return structuredClone({ key_context: mock.homeFixture.key_context, waiting: mock.homeFixture.waiting })
  },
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
  runDobermanRebuildIndexes: async () => {
    mock.rebuildCalls += 1
    if (mock.rebuildResults instanceof Error) throw mock.rebuildResults
    return mock.rebuildResults
  },
  runDobermanMaintenanceInitPlan: (options: { targets: DobermanSniffTarget[] }) => {
    mock.maintenanceInitTargets.push(options.targets)
    const entries = options.targets.map(target => ({ target, folders: [], ...mock.homeFixture.targets[target] }))
    return Promise.resolve({
      placed: [], reason: null,
      planned: entries.filter(item => item.folder && !item.maintenance),
      skipped: entries.filter(item => item.folder && item.maintenance).map(item => ({
        ...item, reason: item.maintenance?.outcome === "rejected" ? "rejected" : "exists",
      })),
    })
  },
}))

/** 標準の整理ルールが置かれている対象の要約（#9。無ければ「整理ルール」の行が出る）。 */
const standardRules = (target: string): DobermanSniffMaintenance =>
  ({ path: `.doggies/maintenance/${target}/MAINTENANCE.md`, outcome: "loaded", organize: "month", folders: [], reason: null, keyword: null, location: null })
type DobermanIndex = { target: DobermanSniffTarget | 'routine'; pages: string[] }
type HomeFixture = DobermanContextStatus & { indexes: DobermanIndex[]; targets: Partial<Record<DobermanSniffTarget, { folder: boolean; maintenance?: DobermanSniffMaintenance }>> }
const TARGETS: DobermanSniffTarget[] = ["minutes", "work", "data"]

/**
 * 整備欄の読み取りの答え。folders に無い対象はフォルダが無い。rules に無い対象は整理ルールが無い（既定は 3 対象とも
 * フォルダと標準のルールあり）。
 */
function homeFixtureOf({ indexes = [], folders, rules }: {
  indexes?: DobermanIndex[]
  folders?: DobermanSniffTarget[]
  rules?: Partial<Record<DobermanSniffTarget, DobermanSniffMaintenance | null>>
} = {}): HomeFixture {
  const targets = Object.fromEntries(TARGETS.map(target => {
    const rule = rules && target in rules ? rules[target] : standardRules(target)
    return [target, { folder: (folders ?? TARGETS).includes(target), ...(rule && { maintenance: rule }) }]
  }))
  return { indexes, targets, key_context: { files: {}, total: 0, limit: 5000, over: false, unreadable: [] }, waiting: null }
}

/** ホームの部品を、doberman-pane.tsx と同じ順に並べる（並びそのものは doberman-pane.test.tsx が確かめる）。 */
function DobermanSniffSection({ projectDir }: { projectDir: string }) {
  return <>
    <DobermanPendingRequests projectDir={projectDir} />
    <HomeJob title={uiT("鍵となる文脈を最新にする")} intro=""><DobermanKeyContextNotes projectDir={projectDir} /></HomeJob>
    <HomeJob title={uiT("フォルダを整える")} intro=""><DobermanOrganizeStatus projectDir={projectDir} /></HomeJob>
    <HomeJob title={uiT("索引を作る")} intro=""><DobermanIndexes projectDir={projectDir} /></HomeJob>
  </>
}

function Harness() {
  const { refreshContextStatus } = useDobermanChat()
  useEffect(() => refreshContextStatus("/project"), [refreshContextStatus])
  return <DobermanSniffSection projectDir="/project" />
}
const mount = () => render(<DobermanChatProvider><Harness /></DobermanChatProvider>)

/** プロジェクトに到達して自動整備（#3489）を始めさせる。 */
function Arrive() {
  const { selectProject } = useWorkspaceFocus()
  useEffect(() => selectProject("/project"), [selectProject])
  return null
}

/** 直近の一括整備の記録に、対象ごとの整備では直らない問題を載せて案件に着く（#237。問題は台帳の記録だけが運ぶ）。 */
function mountWithProblems(problems: Partial<Record<DobermanSniffTarget, DobermanTagProblems>>) {
  const targets = Object.fromEntries(Object.entries(problems).map(([target, value]) => [target, { state: "done" as const, problems: value }]))
  mock.due = { due: false, reason: "not_yet", last: { run_id: "r", trigger: "auto", outcome: "done", targets } }
  return render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
}

/** 「フォルダを整える」のセクション（対象 1 行ずつ）と「索引を作る」のセクション。 */
const folders = (name = "フォルダを整える") => screen.getAllByRole("region", { name })[0]
const indexes = (name = "索引を作る") => screen.getByRole("region", { name })
const indexToggle = () => screen.getByRole("button", { name: /^(索引を見る|View indexes)/ })
/** 対象の行（閉じた行の右端の状況と、開いた中身の両方を含む）。 */
const targetRow = (group: HTMLElement, name: string) => within(group).getByRole("listitem", { name })
/** 閉じた行の右端の状況（直近の一括整備の記録）。無ければ null。 */
const summaryOf = (row: HTMLElement) => row.querySelector("button > span.ml-auto")
/** セクション直下の対象の行（開いた中身の一覧の行は含まない）。 */
const rowsOf = (region: HTMLElement) => Array.from(region.querySelectorAll<HTMLElement>("ul > li[aria-label]")).filter(item => item.parentElement?.parentElement === region)
/** 行を開き、整理ルールの読み込みが終わるのを待つ。 */
async function openRow(row: HTMLElement) {
  const toggle = row.querySelector("button")!
  if (toggle.getAttribute("aria-expanded") !== "true") fireEvent.click(toggle)
  await waitFor(() => expect(within(row).queryByText(/^(読み込み中…|Loading…)$/)).toBeNull())
  return row
}
/** 対象の行を開き、開いた中身（字下げした枠）を返す。右端の状況は含まない。 */
const findRow = async (name: string, group = folders()) => (await openRow(targetRow(group, name))).querySelector("section > div") as HTMLElement
/** 直近の一括整備の記録が行に出るのを待ち、3 行とも開いて「フォルダを整える」のセクションを返す。 */
async function lastGroup(name?: string, group?: HTMLElement) {
  const region = await waitFor(() => { const found = group ?? folders(name); expect(found.querySelector("li button > span.ml-auto")).toBeTruthy(); return found })
  for (const row of rowsOf(region)) await openRow(row)
  return region
}
/** 直近の一括整備の記録を、どの行にも出していない。 */
const noResult = () => expect(folders().querySelector("li button > span.ml-auto")).toBeNull()
/** 開いた中身にある「場所を見る」をすべて開く。 */
const showLocations = (row: HTMLElement) => within(row).queryAllByRole("button", { name: /^(場所を見る|Show locations)$/ }).forEach(button => fireEvent.click(button))

beforeEach(() => {
  mock.due = { due: true, reason: "first" }
  mock.dueFor = {}
  mock.dueCalls = []
  mock.stopRecorded = true
  mock.homeFixture = homeFixtureOf()
  mock.statusCalls = 0
  mock.maintenanceInitTargets = []
  mock.rebuildResults = []
  mock.rebuildCalls = 0
  mock.manual = false
  mock.autoPatrols = []
  mock.log = []
  applyLanguage("ja")
})
afterEach(() => {
  cleanup()
  applyLanguage("ja")
})

describe("整備の欄（#3208）。手動の入口は「今すぐ整備する」1 つ（#236）", () => {
  it.each([
    ["整理ルールの無い・目次のある案件", () => homeFixtureOf({ rules: { minutes: null, work: null }, indexes: [{ target: "work", pages: ["月次"] }] })],
    ["整備済みの案件", () => homeFixtureOf()],
  ])("#236 AC-1: %sでも手動の起動は「今すぐ整備する」1 つで、対象別の「整備する」・件数の選択・対象ごとの案内を出さない", async (_name, homeFixture) => {
    mock.homeFixture = homeFixture()
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    const section = screen.getByRole("region", { name: "整備" })
    // 起動の操作は「今すぐ整備する」だけ（キーコンテクスト・整理ルールの操作は起動ではない）。
    expect(within(section).getAllByRole("button").map(button => button.getAttribute("aria-label") ?? button.textContent).filter(text => /整備/.test(text ?? ""))).toEqual(["今すぐ整備する"])
    expect(screen.queryByRole("button", { name: "整備する" })).toBeNull()
    expect(screen.queryByRole("group", { name: "1 回の件数" })).toBeNull()
    expect(screen.queryByText(/最大 \d+ 件/)).toBeNull()
    expect(screen.queryByText(/目次を作り直します/)).toBeNull()
    // 押す前に、対象・AI の利用・ファイルの移動を読める。
    expect(screen.getByText("AI が議事録・作業・データを整備します。整理ルールに沿ってファイルを移動する場合があります。")).toBeTruthy()
  })

  it("Issue #329 AC-4・AC-5: 対象は 1 行ずつ並び、開閉する項目は最初すべて閉じていて、開くまで整理ルールも索引も読まない", async () => {
    const read = vi.mocked(readObjectPage)
    read.mockClear()
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(rowNames()).toEqual(["議事録", "作業", "データ"])
    expect(screen.getAllByRole("button").filter(button => button.hasAttribute("aria-expanded")).map(button => button.getAttribute("aria-expanded"))).toEqual(["false", "false", "false", "false"])
    expect(mock.maintenanceInitTargets).toEqual([])
    expect(read).not.toHaveBeenCalled()
    // 開いた行の対象だけを調べる。
    await findRow("作業")
    expect(mock.maintenanceInitTargets).toEqual([["work"]])
  })

  it("#237 AC-5: 記録が届かないうちは、閉じた行に状況を出さない", async () => {
    mock.manual = true
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    expect(rowNames()).toEqual(["議事録", "作業", "データ"])
    noResult()
  })
})

describe("自動整備の間の整備の欄（#3489）", () => {
  it("AC-8: 自動整備中であることと停止を出し、手動の整備は押せない。停止はプロセスを落とす", async () => {
    render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
    expect(await screen.findByText("整備中")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "今すぐ整備する" })).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "停止" }))
    expect(mock.autoPatrols[0].cancel).toHaveBeenCalledTimes(1)
    expect(screen.getByText("停止中…")).toBeTruthy()
    expect(screen.queryByRole("button", { name: /停止/ })).toBeNull()
    await act(async () => { mock.autoPatrols[0].onClose() })
    expect(screen.queryByText("整備中")).toBeNull()
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(false)
  })
})

describe("MAINTENANCE.md による振り分けの表示（#3601、#3393 AC-18）", () => {
  const WORK_MAINTENANCE = ".doggies/maintenance/work/MAINTENANCE.md"
  const rejected = (over: Partial<DobermanSniffMaintenance> = {}): DobermanSniffMaintenance =>
    ({ path: WORK_MAINTENANCE, outcome: "rejected", organize: null, folders: [], reason: "reserved_folder", reserved_folder_name: "_draft", keyword: null, location: "folders.1.name", ...over })
  const RESERVED = "「_draft」は予約された名前なので、保存先に指定できません。"

  it("AC-1: 拒否されたら作業の行を出し、理由と場所を出して「整備する」を出さない", async () => {
    mock.homeFixture = homeFixtureOf({ rules: { work: rejected() } })
    mount()
    const row = await findRow("作業")
    expect(within(row).getByText("整理ルール（MAINTENANCE.md）を使えないため、この対象を整備できません。")).toBeTruthy()
    expect(within(row).getByText(`${WORK_MAINTENANCE}（${RESERVED}）`)).toBeTruthy()
    expect(within(row).getByText("場所: folders.1.name")).toBeTruthy()
    expect(within(row).getByText("別のフォルダ名は、「フォルダを整える」の「フォルダの整理のしかたを決める」からドーベルマンに相談できます。")).toBeTruthy()
    expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
    expect((await findRow("議事録")).textContent).toContain("設定済み")
  })

  it("AC-1: 議事録とデータでも、拒否されたら行を出して「整備する」を出さない", async () => {
    mock.homeFixture = homeFixtureOf({ rules: {
      minutes: rejected({ path: ".doggies/maintenance/minutes/MAINTENANCE.md" }),
      data: rejected({ path: ".doggies/maintenance/data/MAINTENANCE.md", reason: "unsafe_entry", location: null }),
    } })
    mount()
    const minutes = await findRow("議事録")
    expect(within(minutes).getByText(`.doggies/maintenance/minutes/MAINTENANCE.md（${RESERVED}）`)).toBeTruthy()
    expect(within(minutes).queryByRole("button", { name: "整備する" })).toBeNull()
    const data = await findRow("データ")
    expect(within(data).queryByRole("button", { name: "整備する" })).toBeNull()
    expect(within(data).queryByText(/^場所:/)).toBeNull()
  })

  it("AC-2: schema の拒否は organize を含めて説明し、対応の無い名前はそのまま出す", async () => {
    mock.homeFixture = homeFixtureOf({ rules: {
      work: rejected({ reason: "schema", keyword: "additionalProperties", location: "secret" }),
      data: rejected({ path: ".doggies/maintenance/data/MAINTENANCE.md", reason: "some_new_reason", location: null }),
    } })
    mount()
    const work = await findRow("作業")
    expect(within(work).getByText(`${WORK_MAINTENANCE}（書けないキーがあります。書けるのは organize・folders と、フォルダの name・description だけです）`)).toBeTruthy()
    expect(within(work).getByText("場所: secret")).toBeTruthy()
    expect(within(await findRow("データ")).getByText(".doggies/maintenance/data/MAINTENANCE.md（some_new_reason）")).toBeTruthy()
  })

  it("AC-7: 英語表示でも、拒否を英語で出す", async () => {
    applyLanguage("en")
    mock.homeFixture = homeFixtureOf({ rules: {
      minutes: rejected({ path: ".doggies/maintenance/minutes/MAINTENANCE.md", reason: "schema", keyword: "additionalProperties", location: "secret" }),
    } })
    mount()
    const minutes = await findRow("Minutes", folders("Organize folders"))
    expect(within(minutes).getByText("Doberman cannot tidy up these items because it cannot use the organization rules in MAINTENANCE.md.")).toBeTruthy()
    expect(within(minutes).getByText(".doggies/maintenance/minutes/MAINTENANCE.md (It has a key that is not allowed. Only organize, folders, and name and description in each folder are allowed)")).toBeTruthy()
    expect(within(minutes).getByText("Location: secret")).toBeTruthy()
    expect(within(minutes).getByText("Fix MAINTENANCE.md, then reopen this panel.")).toBeTruthy()
  })
})

// 目次を開く（#3608）。対象ごとに 1 ファイルを開く。
const MINUTES_ALL_INDEX = "会議.md"
const WORK_INDEX = "月次"
const DATA_INDEX = "価格"
const withPages = (minutes: string[], work: string[], data: string[]): HomeFixture => homeFixtureOf({
  indexes: [{ target: "minutes", pages: minutes }, { target: "work", pages: work }, { target: "data", pages: data }],
})

describe("目次を開く（#3608）", () => {
  it("#321 閉じる前の応答は再展開後の結果を上書きせず、整理ルールの展開は目次を止めない", async () => {
    const read = vi.mocked(readObjectPage)
    read.mockClear()
    let release!: () => void
    read.mockImplementationOnce(() => new Promise(resolve => { release = () => resolve({ counts: { minutes: 1 }, items: [], reason: null, offset: 0 }) }))
    mount()
    const toggle = indexToggle()
    expect(read).not.toHaveBeenCalled()
    expect(mock.maintenanceInitTargets).toEqual([])
    fireEvent.click(toggle)
    fireEvent.click(toggle)
    mock.homeFixture = withPages([], [WORK_INDEX], [])
    fireEvent.click(toggle)
    await findRow("議事録")
    await screen.findByRole("button", { name: "索引を開く" })
    await act(async () => release())
    expect(screen.getAllByRole("button", { name: "索引を開く" })).toHaveLength(1)
    expect(read).toHaveBeenCalledTimes(2)
  })

  it("AC-1: 目次があれば、整備をしていなくても 3 つの対象の行に「目次を開く」があり、押すと目次を表示専用で開く", async () => {
    mock.homeFixture = withPages([MINUTES_ALL_INDEX], [WORK_INDEX], [DATA_INDEX])
    mount()
    fireEvent.click(indexToggle())
    for (const [label, path] of [["議事録", MINUTES_ALL_INDEX], ["作業", WORK_INDEX], ["データ", DATA_INDEX]]) {
      const row = await within(indexes()).findByRole("listitem", { name: label })
      expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
      fireEvent.click(within(row).getByRole("button", { name: "索引を開く" }))
      expect(screen.getByRole("dialog", { name: label })).toBeTruthy()
      expect((await screen.findAllByText(path)).length).toBeGreaterThan(0)
      fireEvent.keyDown(document, { key: "Escape" })
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    }
    expect(mock.autoPatrols).toEqual([])
  })

  it("51件目と前のページを表示できる", async () => {
    mock.homeFixture = withPages(Array.from({ length: 51 }, (_, i) => "会議" + i), [], [])
    mount()
    fireEvent.click(indexToggle())
    fireEvent.click(await screen.findByRole("button", { name: "索引を開く" }))
    fireEvent.click(await screen.findByRole("button", { name: "次のページ" }))
    expect((await screen.findAllByText("会議50")).length).toBeGreaterThan(0)
    fireEvent.click(screen.getByRole("button", { name: "前のページ" }))
    expect((await screen.findAllByText("会議0")).length).toBeGreaterThan(0)
  })

  it("取得失敗を空の一覧と区別する", async () => {
    vi.mocked(readObjectPage).mockRejectedValueOnce(new Error())
    mount()
    fireEvent.click(indexToggle())
    expect(await within(indexes()).findByRole("alert")).toBeTruthy()
    expect(within(indexes()).queryByText("索引はありません")).toBeNull()
  })

  it("AC-2・#237: 自動整備が終わると整備欄を読み直し、手動の整備をしなくても「目次を開く」が出る", async () => {
    render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
    expect(await screen.findByText("整備中")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "索引を開く" })).toBeNull()
    mock.homeFixture = withPages([MINUTES_ALL_INDEX], [WORK_INDEX], [DATA_INDEX])
    await act(async () => { mock.autoPatrols[0].onClose() })
    fireEvent.click(indexToggle())
    await waitFor(() => expect(screen.getAllByRole("button", { name: "索引を開く" })).toHaveLength(3))
    expect(mock.autoPatrols).toHaveLength(1)
  })

  it("AC-3: 目次が無い対象には「目次を開く」を出さない（直らない物で行があっても）", async () => {
    mock.homeFixture = withPages([MINUTES_ALL_INDEX], [], [])
    mountWithProblems({ work: { unreadable: 1 } })
    fireEvent.click(indexToggle())
    expect(within(await within(indexes()).findByRole("listitem", { name: "議事録" })).getByRole("button", { name: "索引を開く" })).toBeTruthy()
    expect(within(indexes()).getAllByRole("listitem").map(item => item.getAttribute("aria-label"))).toEqual(["議事録"])
  })

  it("AC-4: 目次は対象ごとに 1 ファイル（#11）。ボタン 1 つで開ける", async () => {
    mock.homeFixture = withPages([MINUTES_ALL_INDEX], [], [])
    mount()
    fireEvent.click(indexToggle())
    const row = await within(indexes()).findByRole("listitem", { name: "議事録" })
    fireEvent.click(within(row).getByRole("button", { name: "索引を開く" }))
    expect(screen.getByRole("dialog", { name: "議事録" })).toBeTruthy()
  })

  it("目次が無い・読めなかったときは、対象の行を出さない", async () => {
    mock.homeFixture = homeFixtureOf({ indexes: [] })
    mount()
    fireEvent.click(indexToggle())
    expect(await within(indexes()).findByText("索引はありません")).toBeTruthy()
    expect(within(indexes()).queryAllByRole("listitem")).toEqual([])
  })

  it("英語の表示: 目次を開くボタンを英語で出す", async () => {
    applyLanguage("en")
    mock.homeFixture = withPages([MINUTES_ALL_INDEX], [], [])
    mount()
    fireEvent.click(indexToggle())
    expect(await screen.findByRole("button", { name: "Open index" })).toBeTruthy()
    expect(screen.queryByText("Indexes by search pattern")).toBeNull()
  })
})

describe("整理ルールの無い対象と「標準のルールを置く」（#9）", () => {
  it("AC-8: 整理ルールの無い対象は、その行に「標準のルールを置く」を出す。ある対象は設定済みと出す", async () => {
    mock.homeFixture = homeFixtureOf({ rules: { work: null, data: null } })
    mount()
    for (const label of ["作業", "データ"]) {
      const row = await findRow(label)
      expect(within(row).getByText(`整理ルールがありません: ${label}`)).toBeTruthy()
      expect(within(row).getByRole("button", { name: "標準のルールを置く" })).toBeTruthy()
    }
    const minutes = await findRow("議事録")
    expect(minutes.textContent).toContain("設定済み")
    expect(within(minutes).queryByRole("button", { name: "標準のルールを置く" })).toBeNull()
  })

  it("AC-8: 対象フォルダの無い対象・整理ルールが拒否されている対象には「標準のルールを置く」を出さない", async () => {
    mock.homeFixture = homeFixtureOf({
      folders: ["minutes", "data"],
      rules: { minutes: { ...standardRules("minutes"), outcome: "rejected", reason: "invalid_yaml" }, work: null },
    })
    mount()
    expect(within(await findRow("議事録")).getByText("整理ルール（MAINTENANCE.md）を使えないため、この対象を整備できません。")).toBeTruthy()
    expect(within(await findRow("作業")).getByText("整理ルールの対象はありません")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "標準のルールを置く" })).toBeNull()
  })

  it("AC-9: ボタンで確認のダイアログを開き、調べる対象はその行の対象だけ", async () => {
    mock.homeFixture = homeFixtureOf({ rules: { minutes: null, data: null } })
    mount()
    fireEvent.click(within(await findRow("議事録")).getByRole("button", { name: "標準のルールを置く" }))
    expect(await screen.findByRole("dialog", { name: "標準の整理ルールを置く" })).toBeTruthy()
    await waitFor(() => expect(mock.maintenanceInitTargets).toEqual([["minutes"], ["minutes"]]))
  })

  it("英語表示", async () => {
    applyLanguage("en")
    mock.homeFixture = homeFixtureOf({ rules: { minutes: null } })
    mount()
    const row = await findRow("Minutes", folders("Organize folders"))
    expect(within(row).getByText("No organizing rules: Minutes")).toBeTruthy()
    expect(within(row).getByRole("button", { name: "Add the standard rules" })).toBeTruthy()
  })
})

describe("索引を作り直す（Issue #329）", () => {
  const press = async () => fireEvent.click(await screen.findByRole("button", { name: "今すぐ作り直す" }))

  it("AC-10: 「今すぐ作り直す」は索引の作り直しを 1 回だけ頼み、終わったら開いている索引の一覧を読み直す。整備は始めない", async () => {
    const read = vi.mocked(readObjectPage)
    mock.homeFixture = withPages([MINUTES_ALL_INDEX], [], [])
    mount()
    expect(within(indexes()).getByText("索引を作り直します。ファイルは移動せず、AI も使いません。")).toBeTruthy()
    fireEvent.click(indexToggle())
    await within(indexes()).findByRole("listitem", { name: "議事録" })
    read.mockClear()
    mock.homeFixture = withPages([MINUTES_ALL_INDEX], [WORK_INDEX], [])
    await press()
    expect(await screen.findByText("索引を作り直しました")).toBeTruthy()
    expect(mock.rebuildCalls).toBe(1)
    expect(await within(indexes()).findByRole("listitem", { name: "作業" })).toBeTruthy()
    expect(read).toHaveBeenCalledTimes(1)
    expect(mock.autoPatrols).toEqual([])
  })

  it("AC-10: 書けなかった索引は名前と理由を出し、成功と言わない", async () => {
    mock.rebuildResults = [
      { target: "minutes", outcome: "written", reason: null, failed: false },
      { target: "work", outcome: "write_failed", reason: "disk full", failed: true },
      { target: "routine", outcome: "refused_unmarked", reason: null, failed: true },
      { target: "data", outcome: "reissue_failed", reason: "tag_id_reissue_failed", failed: true },
    ]
    mount()
    await press()
    expect((await screen.findByRole("alert")).textContent).toBe("作り直せなかった索引があります: 作業（disk full） / ルーチン（refused_unmarked） / データ（tag_id_reissue_failed）")
    expect(screen.queryByText("索引を作り直しました")).toBeNull()
  })

  it("Issue #335 AC-1: 失敗かどうかは CLI の failed で決め、結果の名前からは決めない", async () => {
    mock.rebuildResults = [
      { target: "minutes", outcome: "skipped", reason: "maintenance_rejected", failed: true },
      { target: "work", outcome: "write_failed", reason: null, failed: false },
    ]
    mount()
    await press()
    expect((await screen.findByRole("alert")).textContent).toBe("作り直せなかった索引があります: 議事録（maintenance_rejected）")
  })

  it("Issue #335 AC-1: CLI を起動できなかったときは、索引ごとの失敗と分けて理由を出し、もう一度押せる", async () => {
    mock.rebuildResults = new Error("spawn failed")
    mount()
    await press()
    expect((await screen.findByRole("alert")).textContent).toBe("索引を作り直せませんでした（spawn failed）")
    expect(screen.queryByText(/作り直せなかった索引があります/)).toBeNull()
    expect(screen.queryByText("索引を作り直しました")).toBeNull()
    expect((screen.getByRole("button", { name: "今すぐ作り直す" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("整備中は押せない", async () => {
    render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
    expect(await screen.findByText("整備中")).toBeTruthy()
    expect((screen.getByRole("button", { name: "今すぐ作り直す" }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("英語表示", async () => {
    applyLanguage("en")
    mount()
    fireEvent.click(await screen.findByRole("button", { name: "Rebuild now" }))
    expect(await screen.findByText("Indexes rebuilt")).toBeTruthy()
  })
})

// Issue #94: 整備では直らない物（形の合わないタグ・決められない重複・切れた参照）と、ルーチンの目次。問題は直近の
// 一括整備の記録が運ぶ（#237。表示のために数え直さない）。
describe("整備では直らない物とルーチンの目次（Issue #94）", () => {
  const ROUTINE_INDEX = "定例"
  const problems = (over: Partial<DobermanTagProblems> = {}): DobermanTagProblems => ({
    unreadable: 0,
    duplicates: [{ id: "work_01", paths: ["3_Work/20261202_元/", "3_Work/20261202_写し/"] }], duplicates_total: 1,
    broken_links: [{ path: "3_Work/20261203_結果/", field: "routine", target: "routine_01" }], broken_links_total: 1,
    ...over,
  })
  const none: DobermanTagProblems = { unreadable: 0, duplicates: [], duplicates_total: 0, broken_links: [], broken_links_total: 0 }

  /** 見出しと同じ塊（直し方と、畳んだ場所の一覧）。 */
  const blockOf = (row: HTMLElement, title: string) => within(row).getByText(title).parentElement!
  /** 塊の「場所を見る」を開く。開くまで一覧は無い。 */
  const openList = (block: HTMLElement) => {
    const toggle = within(block).getByRole("button", { name: "場所を見る" })
    expect(toggle.getAttribute("aria-expanded")).toBe("false")
    fireEvent.click(toggle)
    return block
  }

  it("AC-2〜AC-4: 直らない物しか無くても作業の行を出し、件数を出して、場所は畳む。「整備する」は出さない", async () => {
    mountWithProblems({ minutes: none, work: problems() })
    const row = await findRow("作業")
    // 閉じた行の右端にも、件数を出す（Issue #329）。
    expect(summaryOf(targetRow(folders(), "作業"))!.textContent).toContain("指す先が見つからない参照 1 件")
    const duplicates = openList(blockOf(row, "同じ ID のタグが複数あり、どれが元か決められないもの 1 組（どれも書き換えません）"))
    expect(within(duplicates).getByText("3_Work/20261202_元/、3_Work/20261202_写し/")).toBeTruthy()
    const broken = openList(blockOf(row, "指す先が見つからない参照 1 件"))
    expect(within(broken).getByText("3_Work/20261203_結果/ の使ったルーチン")).toBeTruthy()
    expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
    // 問題の無い対象（議事録）の行には、問題を出さない。
    expect(targetRow(folders(), "議事録").textContent).not.toMatch(/決められない|参照/)
  })

  // Issue #355: 形式の違うタグは画面からは直せないので台帳に載らない。それより前の版が書いた台帳には件数と一覧が
  // 残っているが、どの対象でも閉じた行にも開いた中身にも出さない。
  const MISMATCH_TEXT = /形式の違うタグ|索引に載っていません|付け直します|今のタグに無い項目|古い形/
  const onlyMismatched = (over: Partial<DobermanTagProblems> = {}): DobermanTagProblems =>
    ({ ...none, mismatched: 1, mismatched_items: [{ path: "3_Work/20261102_古い形/", reasons: ["unknown_key"] }], ...over }) as DobermanTagProblems
  it("Issue #355 AC-3: 前の版の台帳に形式の違うタグしか無い議事録・作業・データの行は、閉じても開いても「完了」だけで警告を出さない", async () => {
    const mismatched = onlyMismatched()
    mountWithProblems({ minutes: mismatched, work: mismatched, data: mismatched })
    await lastGroup()
    for (const name of ["議事録", "作業", "データ"]) {
      expect(summaryOf(targetRow(folders(), name))!.textContent).toBe("完了")
      const row = await findRow(name)
      expect(row.textContent).not.toMatch(MISMATCH_TEXT)
      expect(row.querySelector(".text-destructive")).toBeNull()
      expect(within(row).queryByText("場所を見る")).toBeNull()
      expect(row.textContent).toMatch(/最終実行/)
    }
  })

  it("Issue #355 AC-3: 形式の違うタグに読めないタグや整備の失敗が混じっても、それらは従来どおり出す", async () => {
    const tags = onlyMismatched({ unreadable: 2 })
    mock.due = { due: false, reason: "not_yet", last: { run_id: "r", trigger: "auto", outcome: "done", targets: {
      work: { state: "done", failed: 3, remaining: 0, problems: tags },
    } } }
    render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
    await lastGroup()
    const summary = summaryOf(targetRow(folders(), "作業"))!.textContent
    expect(summary).toContain("一部を整備できませんでした")
    expect(summary).toContain("タグを読めないもの 2 件")
    const row = await findRow("作業")
    expect(within(row).getByText("タグを読めないもの 2 件")).toBeTruthy()
    expect(within(row).getByText(/記録上の失敗: 3 件/)).toBeTruthy()
    expect(targetRow(folders(), "作業").textContent).not.toMatch(MISMATCH_TEXT)
  })

  it("一覧に出しきれなかった件数を添え、未知の Property は名前を出さずに汎用の文にする", async () => {
    mountWithProblems({ work: problems({
      broken_links: [{ path: "b/", field: "new_field", target: "x_01" }], broken_links_total: 3,
    }) })
    const row = await findRow("作業")
    showLocations(row)
    expect(within(row).getByText("b/ の参照")).toBeTruthy()
    expect(within(row).getByText("ほか 2 件")).toBeTruthy()
    expect(row.textContent).not.toMatch(/new_field/)
  })

  it("Issue #115: 読めないタグは件数だけを出し、一覧の届かない問題には「場所を見る」を出さない", async () => {
    mountWithProblems({ work: problems({
      unreadable: 2, duplicates: undefined, duplicates_total: 0, broken_links: undefined, broken_links_total: 0,
    }) })
    const row = await findRow("作業")
    expect(within(row).getByText("タグを読めないもの 2 件")).toBeTruthy()
    expect(within(row).queryByText("場所を見る")).toBeNull()
  })

  it("#237: 記録に problems の無い対象（古い台帳）は問題を推測で出さない", async () => {
    mock.due = { due: false, reason: "not_yet", last: { run_id: "r", outcome: "done", targets: { work: { state: "done" } } } }
    render(<WorkspaceFocusProvider><DobermanChatProvider><Arrive /><Harness /></DobermanChatProvider></WorkspaceFocusProvider>)
    await lastGroup()
    expect(summaryOf(targetRow(folders(), "作業"))!.textContent).toBe("完了")
    expect(screen.queryByText(/形式の違うタグ|タグを読めないもの/)).toBeNull()
  })

  it("AC-6: ルーチンの目次があればルーチンの行から開け、無ければ行を出さない", async () => {
    mock.homeFixture = homeFixtureOf({ indexes: [{ target: "routine", pages: [ROUTINE_INDEX] }] })
    mount()
    fireEvent.click(indexToggle())
    const row = await within(indexes()).findByRole("listitem", { name: "ルーチン" })
    expect(within(row).queryByRole("button", { name: "整備する" })).toBeNull()
    fireEvent.click(within(row).getByRole("button", { name: "索引を開く" }))
    expect(screen.getByRole("dialog", { name: "ルーチン" })).toBeTruthy()
    cleanup()
    mock.homeFixture = homeFixtureOf()
    mountWithProblems({ work: problems() })
    fireEvent.click(indexToggle())
    expect(await within(indexes()).findByText("索引はありません")).toBeTruthy()
    expect(screen.queryByRole("listitem", { name: "ルーチン" })).toBeNull()
  })

  it("AC-7: 英語表示では Property・案内が英語になり、名前をそのまま出さない", async () => {
    applyLanguage("en")
    mock.homeFixture = homeFixtureOf({ indexes: [{ target: "routine", pages: [ROUTINE_INDEX] }] })
    mountWithProblems({ work: problems() })
    fireEvent.click(indexToggle())
    const row = await findRow("Work", folders("Organize folders"))
    expect(within(row).getAllByText("Show locations")).toHaveLength(2)
    showLocations(row)
    expect(within(row).getByText("1 set of tags that share an ID, where the original cannot be determined (none are rewritten)")).toBeTruthy()
    expect(within(row).getByText("3_Work/20261202_元/, 3_Work/20261202_写し/")).toBeTruthy()
    expect(within(row).getByText("1 reference whose target cannot be found")).toBeTruthy()
    expect(within(row).getByText("routine used in 3_Work/20261203_結果/")).toBeTruthy()
    expect(row.textContent).not.toMatch(/unknown_key|routine_01|件|形式の違う|old-format/)
    expect(await within(indexes("Build indexes")).findByRole("listitem", { name: "Routines" })).toBeTruthy()
  })
})

/** 「フォルダを整える」の対象の行の名前。 */
function rowNames() {
  return rowsOf(folders()).map(item => item.getAttribute("aria-label"))
}

describe("今すぐ整備する（#226）", () => {
  const nothingToDo = () => { mock.homeFixture = homeFixtureOf() }
  const press = async () => fireEvent.click(await screen.findByRole("button", { name: "今すぐ整備する" }))
  const finish = (result: DobermanPatrolAllPayload) => act(() => { mock.autoPatrols[0].onResult(dobermanPatrolAllResult(result)); mock.autoPatrols[0].onClose() })

  it("AC-5: 未整備が無くても対象・AI の利用・ファイルの移動を常に示し、1 回押すと確認なしで全対象の整備を始める", async () => {
    nothingToDo()
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    const row = screen.getByRole("region", { name: "整備" })
    expect(within(row).getByText("AI が議事録・作業・データを整備します。整理ルールに沿ってファイルを移動する場合があります。")).toBeTruthy()
    await press()
    expect(screen.queryByRole("dialog")).toBeNull()
    expect(mock.autoPatrols.map(run => run.manual)).toEqual([true])
    expect(screen.getByText("整備中")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "今すぐ整備する" })).toBeNull()
    expect((screen.getByRole("button", { name: "停止" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("AC-4: 欄を開くだけでは手動の整備を始めない", async () => {
    nothingToDo()
    mount()
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    await act(async () => {})
    expect(mock.autoPatrols).toEqual([])
  })

  it("AC-3・#237: 完了したら整備欄を読み直し、終わったことを出す", async () => {
    nothingToDo()
    mount()
    await press()
    const before = mock.statusCalls
    finish({ outcome: "done", reason: null, run_id: "r", targets: { minutes: { state: "done" }, work: { state: "done" }, data: { state: "done" } } })
    // 終わり方は直近の一括整備の結果として出す（自動と同じ表示、#235）。
    expect(within(await lastGroup()).getAllByText("完了")).toHaveLength(3)
    await waitFor(() => expect(mock.statusCalls).toBe(before + 1))
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("AC-7: 完了でも残り・拒否のある対象は対象ごとに示し、すべて整備したとは言わない", async () => {
    nothingToDo()
    mount()
    await press()
    finish({ outcome: "done", reason: null, run_id: "r", targets: { minutes: { state: "left", reason: "tried_this_run" }, work: { state: "done" }, data: { state: "rejected" } } })
    const group = await lastGroup()
    expect(within(within(group).getByRole("listitem", { name: "議事録" })).getByText("残りがあります")).toBeTruthy()
    expect(within(within(group).getByRole("listitem", { name: "データ" })).getByText("整理ルールを使えないため、整備しませんでした")).toBeTruthy()
    expect(within(group).getAllByText("完了")).toHaveLength(1)
  })

  it.each([
    ["未完了", { outcome: "unfinished", reason: "provider_limit", run_id: "r", targets: { minutes: { state: "done" }, work: { state: "halted" }, data: { state: "pending" } } },
      "この回は最後まで終えられませんでした（provider_limit）。"],
    ["実行中で始めなかった", { outcome: "done", reason: "running" }, "ほかの整備が実行中のため、始めていません。終わってから、もう一度「今すぐ整備する」を押してください。"],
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
    await lastGroup()
    await press()
    finishAt(1, { outcome: "done", reason: "running" })
    expect(await screen.findByText("ほかの整備が実行中のため、始めていません。終わってから、もう一度「今すぐ整備する」を押してください。")).toBeTruthy()
    expect(within(folders()).getAllByText("完了")).toHaveLength(3)
    await press()
    expect(screen.queryByText("ほかの整備が実行中のため、始めていません。終わってから、もう一度「今すぐ整備する」を押してください。")).toBeNull()
    finishAt(2, { ...done, run_id: "r2" })
    await lastGroup()
    expect(screen.queryByText("ほかの整備が実行中のため、始めていません。終わってから、もう一度「今すぐ整備する」を押してください。")).toBeNull()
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
  const finishAuto = (payload: DobermanPatrolAllPayload, index = 0) =>
    act(() => { mock.autoPatrols[index].onResult(dobermanPatrolAllResult(payload)); mock.autoPatrols[index].onClose() })
  const notDue = (last: DobermanPatrolRun | null | undefined) => ({ due: false, reason: "not_yet", last })

  // #248: 整備欄の日時は直近の一括整備の開始日時（最終実行）だけ。確認日時は CLI の RunLog だけに残り、画面には届かない。
  it.each(["not_yet", "recently_checked"])("#248 AC-1/AC-2: 判定が %s でも「最終確認」を出さず、最終実行は当該実行の started_at のまま", async (reason) => {
    for (const trigger of ["auto", "manual"] as const) {
      mock.due = { due: false, reason, last: runOf({ trigger }) }
      mountArrived()
      await arrive()
      const group = await lastGroup()
      expect(within(targetRow(group, "議事録")).getByText(`最終実行: ${localAt}（${trigger === "auto" ? "自動" : "手動"}）`)).toBeTruthy()
      expect(within(targetRow(group, "議事録")).getByText("完了")).toBeTruthy()
      expect(screen.getByRole("button", { name: "今すぐ整備する" })).toBeTruthy()
      expect(screen.queryByText(/最終確認|未確認/)).toBeNull()
      cleanup()
    }
  })

  it("#248 AC-2: 実行記録が無ければ確認日時を実行日時の代わりに使わず、取得失敗とも区別する", async () => {
    mock.due = notDue(null)
    mountArrived()
    await arrive()
    expect(await screen.findByText("整備記録を確認できません")).toBeTruthy()
    expect(screen.queryByText(/最終実行|最終確認/)).toBeNull()
    cleanup()
    mock.due = new Error("spawn failed")
    mountArrived()
    await arrive()
    expect((await screen.findByRole("alert")).textContent).toBe("整備結果の取得に失敗しました（spawn failed）。")
    expect(screen.getAllByRole("alert")).toHaveLength(1)
    expect(screen.queryByText(/最終確認|未確認|整備記録を確認できません/)).toBeNull()
  })

  it("#248: 英語表示でも Last checked を出さない", async () => {
    applyLanguage("en")
    mock.due = notDue(runOf())
    mountArrived()
    await arrive()
    expect(within(targetRow(await lastGroup("Organize folders"), "Minutes")).getByText(/^Last run: /)).toBeTruthy()
    expect(screen.queryByText(/Last checked|Not checked yet/)).toBeNull()
  })

  it("AC-1: 開き直すと最終実行・自動の区別・対象別の結果と「今すぐ整備する」を出し、未整備の件数と数えている途中は出さない", async () => {
    mock.manual = true  // 整備欄の読み取りは終わらない
    mock.due = notDue(runOf())
    mountArrived()
    await arrive()
    const group = await lastGroup()
    expect(within(targetRow(group, "議事録")).getByText(`最終実行: ${localAt}（自動）`)).toBeTruthy()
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
    noResult()
    expect(screen.queryByText(/完了|未実行|まだ整備/)).toBeNull()
  })

  it("AC-2: 自動・手動の終了直後と、同じ記録を開いたときに受け取った場合で、同じ結果を出す。後の確認だけでは実行日時は変わらない", async () => {
    // 開いたときに受け取る
    mock.due = notDue(runOf())
    mountArrived()
    await arrive()
    /** 対象 3 行の表示（右端の状況と開いた中身）。 */
    const rowsText = async () => rowsOf(await lastGroup()).map(row => row.textContent).join("\n")
    const onArrival = await rowsText()
    cleanup()
    // 自動の終了の知らせで受け取る
    mock.due = { due: true, reason: "changed", last: null }
    mountArrived()
    await arrive()
    await waitFor(() => expect(mock.autoPatrols).toHaveLength(1))
    finishAuto(runOf())
    expect(await rowsText()).toBe(onArrival)
    // 手動の終了の知らせ（同じ記録で trigger だけ違う）。結果は 1 つだけで、古い手動の知らせと並べない。
    fireEvent.click(screen.getByRole("button", { name: "今すぐ整備する" }))
    finishAuto(runOf({ trigger: "manual" }), 1)
    await waitFor(async () => expect(await rowsText()).toBe(onArrival.replaceAll("（自動）", "（手動）")))
    // 後の確認（変更なし）だけでは実行日時を進めない。
    mock.due = { due: false, reason: "recently_checked", last: runOf({ trigger: "manual" }) }
    await reArrive()
    expect(within(targetRow(await lastGroup(), "議事録")).getByText(`最終実行: ${localAt}（手動）`)).toBeTruthy()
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
    expect(await screen.findByText("整備中")).toBeTruthy()
    expect(screen.getByRole("button", { name: "停止" })).toBeTruthy()
    noResult()
    finishAuto(runOf({ run_id: "new", started_at: "2026-12-15T13:00:00+09:00" }))
    const group = await lastGroup()
    expect(within(targetRow(group, "議事録")).getByText(`最終実行: ${localOf("2026-12-15T13:00:00+09:00")}（自動）`)).toBeTruthy()
    expect(screen.queryByRole("button", { name: "停止" })).toBeNull()
    // 台帳が実行中のまま（落ちた・別のプロセス）でも、画面が動かしていない実行には停止を出さない。
    cleanup()
    mock.due = notDue(runOf({ outcome: "running", finished_at: null, targets: { minutes: { state: "running" } } }))
    mountArrived()
    await arrive()
    await lastGroup()
    expect(screen.getByText("この回は終わりの記録がありません。整備中か、途中で終わった可能性があります。")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "停止" })).toBeNull()
    expect(screen.queryByText("完了")).toBeNull()
  })

  it("AC-4: 未完了は正常完了と分け、問い合わせの失敗と last: null を別の表示にする", async () => {
    mock.due = notDue(runOf({ outcome: "unfinished", reason: "failures_left", targets: { minutes: done, work: { state: "halted", failed: 1, remaining: 4 } } }))
    mountArrived()
    await arrive()
    const group = await lastGroup()
    expect(screen.getByText("この回は最後まで終えられませんでした（整備できなかったものが残りました）。")).toBeTruthy()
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
    noResult()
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
    expect(screen.getByText("この回は利用者が停止しました。整備済みの分は残ります。")).toBeTruthy()
    expect(within(targetRow(group, "議事録")).getByText("完了")).toBeTruthy()
    expect(within(targetRow(group, "作業")).getByText("整備中のまま、終わりの記録がありません")).toBeTruthy()
    expect(within(targetRow(group, "データ")).getByText("この回は対象外")).toBeTruthy()
    expect(screen.queryByText(/^停止しました。/)).toBeNull()
  })

  // 主表示と主操作（#260）。主操作は塗りのボタンで、多くても 1 つ。
  const primary = () => screen.getAllByRole("button").filter(button => button.getAttribute("data-variant") === "default").map(button => button.textContent)
  const WAITING_TIDY = [{ kind: "tidy" as const, chat_key: "sk1-tidy", consent: "reply" as const }]
  const allDone = { minutes: done, work: done, data: done }
  /** 例外で出てよいのは「整備済み」を含まない主表示だけ。 */
  const headline = () => ["整備中", "停止中…", "確認待ち", "整備済み"].filter(text => screen.queryByText(text))

  it("#317 整備中も整理の案を開け、完了後も総合判定は出さない。更新案の確認・見送りは出さない（Issue #312 AC-5）", async () => {
    mock.due = { due: true, reason: "changed", last: runOf({ targets: allDone }) }
    mock.homeFixture = { ...homeFixtureOf(), waiting: WAITING_TIDY }
    mountArrived()
    await arrive()
    expect(await screen.findByRole("button", { name: "整理の提案を見る" })).toBeTruthy()
    expect(headline()).toEqual(["整備中"])
    expect(primary().filter(text => text !== "go-project" && text !== "go-other")).toEqual([])
    for (const name of ["提案を見る", "提案を見送る", "提案を確認する"]) expect(screen.queryByRole("button", { name })).toBeNull()
    expect(screen.getByText("議事録で確定した内容は、自動整備が反映します。ほかの変更は、会話で依頼すると内容を確認してから保存します。")).toBeTruthy()
    finishAuto(runOf({ targets: allDone }))
    await waitFor(() => expect(primary()).toEqual(["整理の提案を見る"]))
    // 確認依頼は見出しより上に出て、赤文字の見出しだけで知らせる（Issue #329 AC-8）。
    expect(screen.getAllByRole("heading", { level: 3 })[0].textContent).toBe("確認依頼")
    expect(screen.getByText("確認依頼").className).toContain("text-destructive")
    expect(screen.getByRole("region", { name: "確認依頼" }).className).not.toMatch(/\b(border|bg-)/)
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(false)
    cleanup()
    mock.due = notDue(runOf({ targets: allDone }))
    mock.homeFixture = homeFixtureOf()
    mountArrived()
    await arrive()
    await waitFor(() => expect(screen.getByRole("button", { name: "今すぐ整備する" }).hasAttribute("disabled")).toBe(false))
    expect(headline()).toEqual([])
    expect(primary()).toEqual([])
    expect(screen.getByRole("button", { name: "今すぐ整備する" })).toBeTruthy()
  })

  it.each([
    ["未整備", () => notDue(null), "整備記録を確認できません"],
    ["取得失敗", () => new Error("spawn failed"), "整備結果の取得に失敗しました（spawn failed）。"],
    ["中断", () => notDue(runOf({ outcome: "stopped_by_user" })), "この回は利用者が停止しました。整備済みの分は残ります。"],
    ["部分失敗", () => notDue(runOf()), "整備しきれなかった対象があります: データ"],
    ["ほかのプロセスが整備中", () => ({ due: false, reason: "running", last: runOf({ targets: allDone }) }), /^ほかの整備が実行中のため/],
  ] as const)("#260 AC-3: %s を整備済みと見せず、状況と手動の整備を出す", async (_name, due, text) => {
    mock.due = due()
    mountArrived()
    await arrive()
    expect(await screen.findByText(text)).toBeTruthy()
    await waitFor(() => expect(mock.statusCalls).toBeGreaterThan(1))
    await act(async () => {})
    expect(headline()).toEqual([])
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("#260 AC-3・AC-5: 問い合わせが遅れている間は前回の成功を見せず、手動を理由付きで止める。終わると押せる", async () => {
    mock.due = notDue(runOf({ targets: allDone }))
    mountArrived()
    await arrive()
    await waitFor(() => expect(screen.getByRole("button", { name: "今すぐ整備する" }).hasAttribute("disabled")).toBe(false))
    expect(headline()).toEqual([])
    let answer: (value: DueAnswer) => void = () => {}
    mock.due = new Promise<DueAnswer>(resolve => { answer = resolve })
    mock.dueFor["/other"] = notDue(null)
    await reArrive()
    expect(headline()).toEqual([])
    expect(screen.getByText("整備の状況を確認しています。終わると「今すぐ整備する」を押せます。")).toBeTruthy()
    expect((screen.getByRole("button", { name: "今すぐ整備する" }) as HTMLButtonElement).disabled).toBe(true)
    await act(async () => answer(notDue(runOf({ targets: allDone }))))
    await waitFor(() => expect(screen.getByRole("button", { name: "今すぐ整備する" }).hasAttribute("disabled")).toBe(false))
    expect(headline()).toEqual([])
    fireEvent.click(screen.getByRole("button", { name: "今すぐ整備する" }))
    expect(headline()).toEqual(["整備中"])
  })

  it("#260 AC-3: 確認待ちと部分失敗が重なると、案を主操作にし、失敗の内訳も読める", async () => {
    mock.due = notDue(runOf())
    mock.homeFixture = { ...homeFixtureOf(), waiting: WAITING_TIDY }
    mountArrived()
    await arrive()
    await waitFor(() => expect(primary()).toEqual(["整理の提案を見る"]))
    expect(screen.getByText("整備しきれなかった対象があります: データ")).toBeTruthy()
    expect(within(targetRow(await lastGroup(), "データ")).getByText("記録上の失敗: 2 件（処理の回数で、ファイルの数とは限りません）")).toBeTruthy()
  })

  it("AC-5・#257: 案件を切り替えても表示が混ざらず、判定を待っている間の手動は受け付けないので古い答えが新しい結果を戻さない", async () => {
    let answerOld: (answer: DueAnswer) => void = () => {}
    mock.dueFor["/other"] = notDue(runOf({ run_id: "other", started_at: "2026-12-01T09:00:00+09:00" }))
    mock.dueFor["/project"] = new Promise<DueAnswer>(resolve => { answerOld = resolve })
    mountArrived(<div data-testid="other"><DobermanSniffSection projectDir="/other" /></div>)
    go("go-other")
    go("go-project")
    await waitFor(() => expect(mock.dueCalls).toEqual(["/other", "/project"]))
    // /project の判定を待っている間に押しても始めない（#257）。
    const project = screen.getAllByRole("region", { name: "整備" })[0]
    fireEvent.click(within(project).getByRole("button", { name: "今すぐ整備する" }))
    expect(mock.autoPatrols).toEqual([])
    // 先に尋ねていた判定の答え（前回の記録）が届き、その後に押した手動の整備が終わる（新しい記録）。
    await act(async () => answerOld(notDue(runOf({ run_id: "old", started_at: "2026-12-10T09:00:00+09:00" }))))
    fireEvent.click(within(project).getByRole("button", { name: "今すぐ整備する" }))
    finishAuto(runOf({ run_id: "new", trigger: "manual", started_at: "2026-12-15T14:00:00+09:00" }))
    const newest = `最終実行: ${localOf("2026-12-15T14:00:00+09:00")}（手動）`
    expect(await within(targetRow(await lastGroup(), "議事録")).findByText(newest)).toBeTruthy()
    // 別の案件の欄には、その案件の記録だけ。
    const other = await lastGroup(undefined, within(screen.getByTestId("other")).getByRole("region", { name: "フォルダを整える" }))
    expect(within(targetRow(other, "議事録")).getByText(`最終実行: ${localOf("2026-12-01T09:00:00+09:00")}（自動）`)).toBeTruthy()
    expect(within(other).queryByText(newest)).toBeNull()
    expect(within(other).queryByText(`最終実行: ${localOf("2026-12-10T09:00:00+09:00")}（自動）`)).toBeNull()
  })

  it("AC-6・#237: 整備欄の読み取りの結果が無くても一括整備の結果を出し、表示のための呼び出しを増やさない", async () => {
    mock.manual = true  // 読み取りは何も返さない
    mock.due = notDue(null)
    mountArrived()
    await arrive()
    await screen.findByText("整備記録を確認できません")
    fireEvent.click(screen.getByRole("button", { name: "今すぐ整備する" }))
    const [dues, reads] = [mock.dueCalls.length, mock.statusCalls]
    finishAuto(runOf({ trigger: "manual" }))
    expect(within(targetRow(await lastGroup(), "議事録")).getByText(`最終実行: ${localAt}（手動）`)).toBeTruthy()
    await act(async () => {})
    expect(mock.dueCalls.length).toBe(dues)
    // 終わった後の読み直しは 1 回だけ（#237）。
    expect(mock.statusCalls - reads).toBeLessThanOrEqual(1)
  })
})
