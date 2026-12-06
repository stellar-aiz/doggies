// @vitest-environment jsdom
// #3636: シェパードの左の議事録一覧は Minutes 直下から実際の階層を見せ、表示した後に議事録が月別・年別の
// フォルダへ移っても、古いパスで失敗し続けない。一覧の読み取り（listProjectDir）と本文の読み取りだけを
// 代役のディスクに差し替え、一覧の形・移動の検出と再解決・修正の的・読み直しの契機を通しで確かめる。
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

const { disk, failing, appLog, correctMock, focus, layout } = vi.hoisted(() => ({
  /** プロジェクト → （相対パス → 本文）。 */
  disk: {} as Record<string, Record<string, string>>,
  /** 読めないフォルダ（相対パス → 失敗の kind）。 */
  failing: {} as Record<string, string>,
  appLog: [] as string[],
  correctMock: vi.fn(),
  focus: { handler: null as null | ((event: { payload: boolean }) => void) },
  layout: { project: { name: "ProjA", path: "/proj/a" }, refreshSignal: 0 },
}))

vi.mock("@/components/layout", () => ({
  useActiveProject: () => layout.project,
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn(), refreshTree: vi.fn(), refreshSignal: layout.refreshSignal }),
}))
vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({ states: { shepherd: { phase: "completed", assets: {} } }, consentGiven: true, giveConsent: vi.fn() }),
}))
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))
vi.mock("@/lib/app-log", () => ({
  appendAppLog: vi.fn(async (line: string) => { appLog.push(line) }),
  recordAppDiagnostic: vi.fn(),
}))
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({
    onFocusChanged: async (handler: (event: { payload: boolean }) => void) => {
      focus.handler = handler
      return () => { focus.handler = null }
    },
  }),
}))
vi.mock("@/lib/chat", () => ({
  runShepherdCorrect: (options: unknown) => {
    correctMock(options)
    return { promise: new Promise(() => {}), cancel: vi.fn() }
  },
}))
vi.mock("@/lib/shepherd", () => ({
  runShepherdListen: vi.fn(),
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
// 一覧は右ツリーと同じ listProjectDir で読む。代役は disk のファイルからフォルダの直下を組み立てる。
vi.mock("@/lib/tree", () => {
  class DirListError extends Error {
    readonly kind: string
    constructor(kind: string, message: string) { super(message); this.kind = kind }
  }
  return {
    DirListError,
    listTree: vi.fn(async () => { throw new Error("full listing is not used by the rail") }),
    listProjectDir: vi.fn(async (projectDir: string, rel: string) => {
      if (failing[rel]) throw new DirListError(failing[rel], `cannot list ${rel}`)
      const prefix = `${rel}/`
      const below = Object.keys(disk[projectDir] ?? {}).filter((f) => f.startsWith(prefix)).map((f) => f.slice(prefix.length))
      if (below.length === 0) throw new DirListError("missing", `missing ${rel}`)
      const entries = new Map<string, { name: string; type: "folder" | "file" }>()
      for (const rest of below) {
        const [head, ...tail] = rest.split("/")
        entries.set(head, { name: head, type: tail.length ? "folder" : "file" })
      }
      return { entries: [...entries.values()] }
    }),
  }
})
vi.mock("@/lib/project-files", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/project-files")>()),
  readProjectFileForEdit: vi.fn(async (projectDir: string, relPath: string) => {
    const text = disk[projectDir]?.[relPath]
    return text === undefined ? { status: "missing" } : { status: "ready", text }
  }),
  writeProjectFile: vi.fn(async () => {}),
}))

import { listProjectDir } from "@/lib/tree"
import { writeProjectFile } from "@/lib/project-files"
import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { ListenSessionProvider } from "@/hooks/listen-session-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"

window.HTMLElement.prototype.scrollIntoView = vi.fn()

const A = "/proj/a"
const ROOT = "1_Communication/Minutes"
const F = "20261130_1000_定例.md"

beforeEach(() => {
  disk[A] = {
    [`${ROOT}/INDEX.md`]: "目次",
    [`${ROOT}/${F}`]: "本文F",
    [`${ROOT}/202610/20261020_十月.md`]: "本文十月",
    [`${ROOT}/202609/20260901_九月.md`]: "本文九月",
  }
})

afterEach(() => {
  cleanup()
  window.localStorage.clear()
  vi.clearAllMocks()
  for (const key of Object.keys(disk)) delete disk[key]
  for (const key of Object.keys(failing)) delete failing[key]
  appLog.length = 0
  focus.handler = null
  layout.project = { name: "ProjA", path: A }
  layout.refreshSignal = 0
})

const tree = () => (
  <ListenSessionProvider>
    <MinutesJobProvider><PostMeetingExtrasProvider><MinutesCorrectChatProvider>
      <PaneLayoutProvider><ShepherdPane /></PaneLayoutProvider>
    </MinutesCorrectChatProvider></PostMeetingExtrasProvider></MinutesJobProvider>
  </ListenSessionProvider>
)

const rail = () => within(screen.getByRole("navigation", { name: "議事録・記録一覧" }))
const listedDirs = () => vi.mocked(listProjectDir).mock.calls.map(([, rel]) => rel)
const railLines = () => appLog.filter((line) => line.startsWith("[shepherd-minutes]"))

/** 旧パスの議事録を月フォルダへ移す（一覧はまだ旧パスを持っている）。 */
function move(from: string, to: string) {
  disk[A][to] = disk[A][from]
  delete disk[A][from]
}

function sendCorrect(prompt: string) {
  fireEvent.change(screen.getByPlaceholderText("シェパードに議事録の修正を依頼… (Enter で送信)"), { target: { value: prompt } })
  fireEvent.click(screen.getByLabelText("送信"))
}

it("AC-7/AC-8: 初期表示は Minutes 直下だけを読み、議事録と月を新しい順に並べる。直下の INDEX.md もただの議事録として並ぶ（Issue #35）", async () => {
  render(tree())
  await rail().findByRole("button", { name: F })
  const buttons = rail().getAllByRole("button").map((b) => b.textContent)
  expect(buttons).toEqual(["INDEX.md", F, "202610", "202609"])
  expect(listedDirs()).toEqual([ROOT])

  // INDEX.md も押すと開ける。
  fireEvent.click(rail().getByRole("button", { name: "INDEX.md" }))
  expect(await screen.findByText("目次")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Close" }))

  // 月を開くとその直下だけを読み、実際の配下の議事録を開ける。
  fireEvent.click(rail().getByRole("button", { name: "202610" }))
  fireEvent.click(await rail().findByRole("button", { name: "20261020_十月.md" }))
  expect(await screen.findByText("本文十月")).toBeTruthy()
  expect(listedDirs()).toEqual([ROOT, `${ROOT}/202610`])
  expect(railLines()).toContain("[shepherd-minutes] listed outcome=ready depth=1 folders=0 minutes=1 reason=expand")
})

it("AC-1/AC-3/AC-5: 一覧を読んだ後に月フォルダへ移った議事録は、移った先を開き、修正の的も移った先にする", async () => {
  render(tree())
  const stale = await rail().findByRole("button", { name: F })
  move(`${ROOT}/${F}`, `${ROOT}/202611/${F}`)

  fireEvent.click(stale)
  expect(await screen.findByText("本文F")).toBeTruthy()
  expect(screen.getByRole("dialog").textContent).toContain(`${ROOT}/202611/${F}`)
  expect(railLines()).toContain("[shepherd-minutes] resolve outcome=resolved candidates=1 from_depth=0 to_depth=1")
  // 名前・パスは記録しない。
  expect(railLines().some((line) => line.includes(F) || line.includes("202611"))).toBe(false)

  sendCorrect("参加者を足して")
  expect(correctMock).toHaveBeenLastCalledWith(expect.objectContaining({ minutesPath: `${ROOT}/202611/${F}` }))

  // 一覧も読み直され、移った先の月が現れる。
  fireEvent.click(screen.getByRole("button", { name: "Close" }))
  expect(await rail().findByRole("button", { name: "202611" })).toBeTruthy()
  expect(rail().queryByRole("button", { name: F })).toBeNull()
})

it("AC-2: 開いて閉じた後に年/月フォルダへ移した議事録も、開き直すと本文が出る", async () => {
  render(tree())
  fireEvent.click(await rail().findByRole("button", { name: F }))
  expect(await screen.findByText("本文F")).toBeTruthy()
  fireEvent.click(screen.getByRole("button", { name: "Close" }))
  move(`${ROOT}/${F}`, `${ROOT}/2026/202611/${F}`)

  fireEvent.click(rail().getByRole("button", { name: F }))
  expect(await screen.findByText("本文F")).toBeTruthy()
  expect(screen.getByRole("dialog").textContent).toContain(`${ROOT}/2026/202611/${F}`)
})

it.each([
  ["同名が複数", () => { disk[A][`${ROOT}/202611/${F}`] = "別の本文"; move(`${ROOT}/${F}`, `${ROOT}/2026/202611/${F}`) },
    "同じ名前の議事録が複数あります。左の一覧から開き直してください。", "resolve outcome=ambiguous candidates=2 from_depth=0"],
  ["削除", () => { delete disk[A][`${ROOT}/${F}`] },
    "議事録が見つかりません。移動または削除された可能性があります。左の一覧から開き直してください。", "resolve outcome=deleted candidates=0 from_depth=0"],
  ["一覧を読めない", () => { move(`${ROOT}/${F}`, `${ROOT}/202611/${F}`); failing[`${ROOT}/202610`] = "read" },
    "議事録の場所を確かめられませんでした。左の一覧を更新してから開き直してください。", "resolve outcome=failed kind=read from_depth=0"],
  ["探索の上限より深い", () => { move(`${ROOT}/${F}`, `${ROOT}/a/b/c/d/${F}`) },
    "議事録の場所を確かめられませんでした。左の一覧を更新してから開き直してください。", "resolve outcome=failed kind=depth_limit from_depth=0"],
])("AC-3: %s なら開かず、修正も保存もさせず、探し続けない", async (_label, change, message, line) => {
  render(tree())
  const stale = await rail().findByRole("button", { name: F })
  change()
  fireEvent.click(stale)

  expect(await screen.findByText(message)).toBeTruthy()
  expect(railLines()).toContain(`[shepherd-minutes] ${line}`)
  expect(screen.queryByText("本文F")).toBeNull()
  expect(screen.queryByText("別の本文")).toBeNull()
  fireEvent.change(screen.getByPlaceholderText("シェパードに議事録の修正を依頼… (Enter で送信)"), { target: { value: "直して" } })
  expect((screen.getByLabelText("送信") as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(screen.getByLabelText("送信"))
  expect(correctMock).not.toHaveBeenCalled()
  expect(writeProjectFile).not.toHaveBeenCalled()

  // 探索は 1 回だけ（その後の一覧の読み直しを除いて、listProjectDir が増え続けない）。
  const settled = vi.mocked(listProjectDir).mock.calls.length
  await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
  expect(vi.mocked(listProjectDir).mock.calls.length).toBe(settled)
  expect(railLines().filter((l) => l.includes("resolve outcome="))).toHaveLength(1)
})

it("AC-4: 修正の会話が旧パスを持ったまま議事録が移っても、移った先を開き、旧パスへ戻さずに続ける", async () => {
  window.localStorage.setItem("doggies:shepherd-correct:sessions-v1", JSON.stringify({
    [`${A}::${ROOT}/${F}`]: { minutesRelPath: `${ROOT}/${F}`, sessionId: "s1" },
  }))
  render(tree())
  const stale = await rail().findByRole("button", { name: F })
  move(`${ROOT}/${F}`, `${ROOT}/202611/${F}`)
  fireEvent.click(stale)
  expect(await screen.findByText("本文F")).toBeTruthy()

  sendCorrect("決定事項を直して")
  expect(correctMock).toHaveBeenLastCalledWith(expect.objectContaining({
    minutesPath: `${ROOT}/202611/${F}`, conversationKey: `${ROOT}/${F}`, resumeSessionId: "s1",
  }))
  expect(screen.getByRole("dialog").textContent).toContain(`${ROOT}/202611/${F}`)
  expect(JSON.parse(window.localStorage.getItem("doggies:shepherd-correct:sessions-v1") ?? "{}")).toEqual({
    [`${A}::${ROOT}/${F}`]: { minutesRelPath: `${ROOT}/202611/${F}`, sessionId: "s1" },
  })
})

it("AC-9: 整備完了の合図とウィンドウ復帰で、表示中の階層（開いている月を含む）を読み直す", async () => {
  const { rerender } = render(tree())
  fireEvent.click(await rail().findByRole("button", { name: "202610" }))
  await rail().findByRole("button", { name: "20261020_十月.md" })

  // 整備が直下と十月の議事録を月別に移した。直下に残るのは INDEX.md だけ（Issue #35）。
  move(`${ROOT}/${F}`, `${ROOT}/202611/${F}`)
  move(`${ROOT}/202610/20261020_十月.md`, `${ROOT}/202610/x/20261020_十月.md`)
  layout.refreshSignal = 1
  rerender(tree())
  expect(await rail().findByRole("button", { name: "202611" })).toBeTruthy()
  await waitFor(() => expect(rail().queryByRole("button", { name: F })).toBeNull())
  expect(await rail().findByRole("button", { name: "x" })).toBeTruthy()
  expect(railLines()).toContain("[shepherd-minutes] listed outcome=ready depth=0 folders=3 minutes=1 reason=files")

  disk[A][`${ROOT}/20261201_新しい.md`] = "新しい"
  await act(async () => { focus.handler?.({ payload: true }) })
  expect(await rail().findByRole("button", { name: "20261201_新しい.md" })).toBeTruthy()
  expect(railLines().some((l) => l.endsWith("reason=focus"))).toBe(true)
})

it("AC-9: プロジェクトを替えた後に届いた前のプロジェクトの一覧は捨てる", async () => {
  disk["/proj/b"] = { [`${ROOT}/20261115_B.md`]: "本文B" }
  let releaseA: () => void = () => {}
  const real = vi.mocked(listProjectDir).getMockImplementation()!
  vi.mocked(listProjectDir).mockImplementationOnce((dir, rel) =>
    new Promise((resolve) => { releaseA = () => resolve(real(dir, rel)) }))
  const { rerender } = render(tree())
  await waitFor(() => expect(listedDirs()).toEqual([ROOT]))

  layout.project = { name: "ProjB", path: "/proj/b" }
  rerender(tree())
  expect(await rail().findByRole("button", { name: "20261115_B.md" })).toBeTruthy()
  await act(async () => { releaseA() })
  expect(rail().queryByRole("button", { name: F })).toBeNull()
  expect(rail().getByRole("button", { name: "20261115_B.md" })).toBeTruthy()
  expect(railLines()).toContain("[shepherd-minutes] listed outcome=stale depth=0 reason=initial")
})
