// @vitest-environment jsdom
// チャットのメンション（#177 第 3 段）。パネル・HuskyMentionsProvider・lib を実物のまま通し、CLI の起動だけを差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"
import type { DoggiesEnvelope, SpawnDoggiesOptions } from "@/lib/doggies"
import type { Mention } from "@/lib/husky-mentions"

type Emit = (event: string, payload: unknown) => void
const cli = vi.hoisted(() => ({
  calls: [] as SpawnDoggiesOptions[],
  provides: ["mentions", "notification"] as string[],
  rows: [] as unknown[] | null,
  errors: [] as unknown[],
  killed: 0,
  check: null as unknown as (emit: Emit, close: (code: number) => void) => void,
  reply: null as unknown as (emit: Emit, close: (code: number) => void, text: string | null) => void,
  diagnostic: vi.fn(),
  project: { name: "ProjA", path: "/proj/a" },
}))
vi.mock("@/lib/doggies", () => ({
  spawnDoggies: async (options: SpawnDoggiesOptions) => {
    cli.calls.push(options)
    const emit: Emit = (event, payload) => options.onEvent({ event, payload } as DoggiesEnvelope)
    const close = (code: number) => options.onClose?.({ code, signal: null })
    const verb = options.args.slice(0, 2).join(" ")
    queueMicrotask(() => {
      if (verb === "connector list") emit("connectors_listed", { connectors: [{ name: "any-chat", status: "installed", provides: cli.provides }] })
      else if (verb === "husky mentions") { if (cli.rows) emit("husky_mentions_listed", { mentions: cli.rows, errors: cli.errors }) }
      else if (verb === "husky answer-mentions") return cli.check(emit, close)
      else if (verb === "husky reply-mention") return cli.reply(emit, close, options.stdinLine ? JSON.parse(options.stdinLine).text : null)
      close(0)
    })
    return { kill: async () => { cli.killed++ }, terminate: async () => {} }
  },
}))
vi.mock("@/lib/project-settings", () => ({ getProjectSetting: async () => "claude" }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: cli.diagnostic, appendAppLog: async () => {} }))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => cli.project,
  useSelectedPaths: () => ({ paths: [], toggle: () => {}, clear: () => {}, openTree: () => {} }),
}))
vi.mock("@/hooks/useProjects", () => ({ useProjects: () => ({ projects: PROJECTS }) }))
const PROJECTS = [{ name: "ProjA", path: "/proj/a" }, { name: "ProjB", path: "/proj/b" }]
vi.mock("@/hooks/use-project-type", () => ({ useProjectType: () => null }))
vi.mock("@/components/ai-agent/shepherd-pane", () => ({ ShepherdPane: () => null }))
vi.mock("@/components/ai-agent/doberman-pane", () => ({ DobermanPane: () => null }))
vi.mock("@/hooks/useDobermanChat", () => ({ useDobermanTabNotice: () => ({ count: 0, label: "" }) }))
vi.mock("@/lib/chat-journal", () => ({ loadHuskyChats: async () => [] }))
vi.mock("@/lib/binds", () => ({ listBinds: async () => ({ pending: [], pendingResolved: [] }), approveBind: async () => {} }))
vi.mock("@/lib/husky-jobs", () => ({ listHuskyJobs: async () => [] }))
vi.mock("@/components/markdown-preview-dialog", () => ({
  MarkdownPreviewDialog: ({ relPath, readOnly }: { relPath: string; readOnly?: boolean }) => <p>preview {relPath} {String(readOnly)}</p>,
}))
vi.mock("@/components/ai-agent/model-badge", () => ({ ModelBadge: () => null }))

import { AiAgentPanel } from "@/components/ai-agent-panel"
import { HuskyMentionsProvider } from "@/hooks/husky-mentions-provider"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { useHuskyMentions } from "@/hooks/useHuskyMentions"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"

const row = (more: Partial<Mention> = {}): Mention => ({
  id: "m1", connector: "any-chat", sha256: "aa", at: new Date().toISOString(), text: "@doggies 期限はいつ？", thread_messages: 3,
  status: "draft", question: "期限はいつか", answer: "14 日です。", sent_text: null, sources: ["1_Communication/Minutes/a.md"], reason: null, ...more,
})
const received = (n: number) => ({ connector: "any-chat", ok: true, received: n, others: 0, expired: 0, duplicates: 0, restarted: null })
const refused = (detail_code: string, message = "直し方の文") => ({ connector: "any-chat", ok: false, detail_code, message })
const quiet: typeof cli.check = (emit, close) => {
  emit("husky_mentions_received", received(0)); emit("husky_mentions_answering", { count: 0 }); emit("husky_mentions_finished", { ok: true }); close(0)
}
const failWith = (code: string): typeof cli.check => (emit, close) => {
  emit("husky_mentions_received", refused(code)); emit("husky_mentions_answering", { count: 0 }); emit("husky_mentions_finished", { ok: false }); close(1)
}

const of = (verb: string) => cli.calls.filter((c) => c.args.slice(0, 2).join(" ") === verb)
const checks = (dir?: string) => of("husky answer-mentions").filter((c) => !dir || c.args.at(-1) === dir)
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const click = async (name: string | RegExp) => { await act(async () => { fireEvent.click(screen.getByRole("button", { name })) }); await pass(0) }
const records = () => cli.diagnostic.mock.calls.map(([f]) => f).filter((f) => f.event === "husky_mentions")

/** Husky のタブを開き、稼働の有無を見えるようにする。 */
function Probe() {
  const { setAgent } = useWorkspaceFocus()
  const mentions = useHuskyMentions()
  const since = mentions?.projects["/proj/a"]?.answeringSince
  return <><button onClick={() => setAgent("work")}>husky</button><button onClick={() => mentions?.settingsSaved()}>saved</button><output data-testid="run">{since == null ? "idle" : "answering"}</output></>
}
const App = () => (
  <PaneLayoutProvider><WorkspaceFocusProvider><HuskyMentionsProvider><Probe /><AiAgentPanel /></HuskyMentionsProvider></WorkspaceFocusProvider></PaneLayoutProvider>
)
async function open() {
  const view = render(<App />)
  await click("husky")
  await pass(10)
  return view
}

const saved = new Map<string, string>()
beforeEach(() => {
  vi.useFakeTimers({ now: new Date("2026-12-13T12:00:00Z") })
  saved.clear()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => saved.get(k) ?? null, setItem: (k: string, v: string) => void saved.set(k, v), removeItem: (k: string) => void saved.delete(k),
  })
  Element.prototype.scrollIntoView = vi.fn()
  cli.calls = []
  cli.provides = ["mentions", "notification"]
  cli.rows = [row()]
  cli.errors = []
  cli.killed = 0
  cli.check = quiet
  cli.reply = (emit, close) => { emit("husky_mention_replied", { id: "m1", status: "sent", reason: null, message: null }); close(0) }
  cli.project = PROJECTS[0]
  cli.diagnostic.mockClear()
})
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe("見回り", () => {
  it("1 分ごとに見に行き、何も無い回は一覧を読み直さず、記録は件数と時間だけ", async () => {
    await open()
    expect(checks()).toHaveLength(1)
    expect(checks()[0].args).toEqual(["husky", "answer-mentions", "--backend", "claude", "--receive", "--json", "--", "/proj/a"])
    await pass(60_000)
    await pass(60_000)
    expect(checks()).toHaveLength(3)
    expect(of("husky mentions")).toHaveLength(1)
    expect(records()[0]).toEqual({ event: "husky_mentions", mention_action: "checked", mention_outcome: "quiet", received_count: 0, answering_count: 0, duration_ms: expect.any(Number), code: 0 })
  })

  it("前の回が終わるまで次を起動しない。答えている間だけ稼働に載る", async () => {
    let finish = () => {}
    cli.check = (emit, close) => {
      emit("husky_mentions_received", received(1)); emit("husky_mentions_answering", { count: 1 })
      finish = () => { emit("husky_mentions_finished", { ok: true }); close(0) }
    }
    await open()
    expect(screen.getByTestId("run").textContent).toBe("answering")
    await pass(300_000)
    expect(checks()).toHaveLength(1)
    await act(async () => finish())
    await pass(0)
    expect(screen.getByTestId("run").textContent).toBe("idle")
    await pass(1_000)
    expect(checks()).toHaveLength(2)
  })

  it("案件を切り替えても、開いた案件を見続ける", async () => {
    const view = await open()
    cli.project = PROJECTS[1]
    view.rerender(<App />)
    await pass(10)
    const before = checks("/proj/a").length
    await pass(60_000)
    expect(checks("/proj/a")).toHaveLength(before + 1)
    expect(checks("/proj/b").length).toBeGreaterThanOrEqual(2)
  })

  it("止めると次から見に行かず、開き直しても止まったまま。再開するとすぐ見に行く", async () => {
    await open()
    await click("止める")
    await pass(300_000)
    expect(checks()).toHaveLength(1)
    cleanup()
    await open()
    expect(screen.getByText("メンションを見ていません")).toBeTruthy()
    expect(checks()).toHaveLength(1)
    expect(screen.getByText("@doggies 期限はいつ？")).toBeTruthy()
    await click("再開")
    await pass(0)
    expect(checks()).toHaveLength(2)
  })

  it("設定が足りなければ理由を出して繰り返さず、「もう一度試す」で見に行く", async () => {
    cli.check = failWith("no_user_id")
    await open()
    expect(screen.getByRole("alert").textContent).toBe("直し方の文")
    await pass(3_600_000)
    expect(checks()).toHaveLength(1)
    cli.check = quiet
    await click("もう一度試す")
    await pass(0)
    expect(checks()).toHaveLength(2)
    expect(screen.getByText("メンションを見ています・確認モード")).toBeTruthy()
  })

  it("つながらない失敗は間隔を倍に延ばし、直ったら 1 分に戻す", async () => {
    cli.check = failWith("timeout")
    await open()
    await pass(60_000)
    expect(checks()).toHaveLength(1)
    await pass(60_000)
    expect(checks()).toHaveLength(2)
    cli.check = quiet
    await pass(240_000)
    expect(checks()).toHaveLength(3)
    await pass(60_000)
    expect(checks()).toHaveLength(4)
  })

  it("ほかの処理の途中の物があれば、何も無い回でも読み直し、終わったら読み直さない", async () => {
    cli.rows = [row({ status: "answering", answer: null })]
    await open()
    expect(screen.getByText("下書きを作成中")).toBeTruthy()
    cli.rows = [row()]
    await pass(60_000)
    expect(screen.getByText("下書きあり")).toBeTruthy()
    const read = of("husky mentions").length
    await pass(180_000)
    expect(of("husky mentions")).toHaveLength(read)
  })

  it("チャットの設定が無い案件と connector の無い案件は、設定を保存すると見に行き始める", async () => {
    cli.check = failWith("missing_settings")
    await open()
    await pass(600_000)
    expect(checks()).toHaveLength(1)
    cli.check = quiet
    await click("saved")
    expect(checks()).toHaveLength(2)
    expect(screen.getByRole("button", { name: "止める" })).toBeTruthy()
    cleanup()
    cli.calls = []
    cli.provides = ["notification"]
    await open()
    cli.provides = ["mentions", "notification"]
    await click("saved")
    expect(checks()).toHaveLength(1)
  })

  it("走っている間に設定を保存したら、終わってすぐ見に行く", async () => {
    let finish = () => {}
    cli.check = (emit, close) => { finish = () => failWith("missing_settings")(emit, close) }
    await open()
    await click("saved")
    cli.check = quiet
    await act(async () => finish())
    await pass(10)
    expect(checks()).toHaveLength(2)
    expect(screen.getByRole("button", { name: "止める" })).toBeTruthy()
  })

  it("終わらない回は上限で止めて、次の回に進む", async () => {
    cli.check = () => {}
    await open()
    await pass(39 * 60_000)
    expect([checks().length, cli.killed]).toEqual([1, 0])
    cli.check = quiet
    await pass(2 * 60_000)
    expect([checks().length, cli.killed]).toEqual([2, 1])
    expect(records().map((r) => r.mention_outcome)).toContain("no_result")
  })

  it("一覧を読めない connector があれば、前の一覧を残して記録する。使えないファイルの数も記録する", async () => {
    cli.rows = [row({ status: "unconfirmed" })]
    await open()
    cli.rows = []
    cli.errors = [refused("unsafe_path")]
    cli.check = (emit, close) => {
      emit("husky_mentions_received", received(1)); emit("husky_mentions_finished", { ok: true, unusable: 2 }); close(0)
    }
    await pass(60_000)
    expect(screen.getByText("送れたか要確認")).toBeTruthy()
    expect(records().map((r) => r.mention_action)).toContain("list_failed")
    expect(records().at(-2) ?? {}).toMatchObject({ unusable_count: 2 })
  })

  it("終わりの行が無いまま落ちたら、動いているように見せない", async () => {
    cli.check = (_emit, close) => close(1)
    await open()
    expect(screen.getByText("メンションの処理に失敗しました")).toBeTruthy()
    expect(records()[0].mention_outcome).toBe("no_result")
  })

  it.each([
    ["受け取れる connector が無い", () => { cli.provides = ["notification"] }, 0],
    ["この案件でチャットの設定をしていない", () => { cli.check = failWith("missing_settings") }, 1],
  ])("%s なら何も出さない", async (_name, arrange, times) => {
    arrange()
    await open()
    await pass(600_000)
    expect(checks()).toHaveLength(times)
    expect(screen.queryByRole("region", { name: "メンションの見回り" })).toBeNull()
    expect(screen.queryByText("@doggies 期限はいつ？")).toBeNull()
  })
})

describe("確認と送信", () => {
  const openDraft = async () => { await open(); await click(/期限はいつ/) }

  it("押すまで送らず、直した文を改行ごと標準入力で渡す。argv に文を載せない", async () => {
    await openDraft()
    expect(screen.getByLabelText("確認待ちのメンション 1 件")).toBeTruthy()
    expect(of("husky reply-mention")).toHaveLength(0)
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "1 行目\n2 行目" } })
    cli.rows = [row({ status: "sent", sent_text: "1 行目\n2 行目" })]
    await click("スレッドに送る")
    const [sent] = of("husky reply-mention")
    expect(sent.args).toEqual(["husky", "reply-mention", "--connector", "any-chat", "--sha256", "aa", "--action", "send", "--json", "--", "/proj/a", "m1"])
    expect(JSON.parse(sent.stdinLine!)).toEqual({ text: "1 行目\n2 行目" })
    expect(sent.stdinLine).not.toContain("\n")
    expect(screen.getByText("送った返信")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "スレッドに送る" })).toBeNull()
    expect(records().at(-1)).toEqual({ event: "husky_mentions", mention_action: "replied", reply_action: "send", ok: true, duration_ms: expect.any(Number) })
  })

  it("送っている間は送信中になり、続けて押せない", async () => {
    cli.reply = () => {}
    await openDraft()
    await click("スレッドに送る")
    expect(screen.queryByRole("button", { name: "スレッドに送る" })).toBeNull()
    expect((screen.getByRole("button", { name: "送っています…" }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("断られたら理由を出し、直した文を残す", async () => {
    cli.reply = (emit, close) => { emit("husky_mention_replied", { id: "m1", status: null, reason: "url", message: "URL が入っています" }); close(1) }
    await openDraft()
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "https://example.com" } })
    await click("スレッドに送る")
    expect(screen.getByRole("alert").textContent).toBe("URL が入っています")
    await click("戻る")
    await click(/期限はいつ/)
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("https://example.com")
  })

  it("送れたか分からなければ自動で送り直さず、利用者が選ぶ", async () => {
    cli.rows = [row({ status: "unconfirmed", sent_text: "送った文" })]
    await openDraft()
    await pass(600_000)
    expect(of("husky reply-mention")).toHaveLength(0)
    await click("届いていないので、もう一度送る")
    await click("届いていた")
    const [resend, delivered] = of("husky reply-mention")
    expect([resend.args[7], JSON.parse(resend.stdinLine!).text]).toEqual(["resend", "送った文"])
    expect([delivered.args[7], delivered.stdinLine]).toEqual(["delivered", undefined])
  })

  it("送った後に一覧を読めなければ、送れたとも未送信とも決めない", async () => {
    await openDraft()
    cli.rows = null
    cli.reply = (_emit, close) => close(1)
    await click("スレッドに送る")
    expect(screen.queryByRole("button", { name: "スレッドに送る" })).toBeNull()
    expect(screen.getByRole("button", { name: "届いていた" })).toBeTruthy()
    expect(records().map((r) => r.mention_action)).toContain("list_failed")
  })

  it("先頭の宛先 1 つは出さず、次の行から始まる質問も一覧に出す。ほかの宛先は残す", async () => {
    cli.rows = [row({ text: "<@U0ABC>\n<@U0DEF> の期限はいつ？", question: null }), row({ id: "m2", text: "<@U0ABC|doggies> 場所は <@U0DEF> に聞く？", question: null })]
    await open()
    expect(screen.getByText("<@U0DEF> の期限はいつ？")).toBeTruthy()
    expect(screen.getByText("場所は <@U0DEF> に聞く？")).toBeTruthy()
  })

  it("根拠のファイルを読むだけで開き、会話に戻れる", async () => {
    await openDraft()
    await click("1_Communication/Minutes/a.md")
    expect(screen.getByText("preview 1_Communication/Minutes/a.md true")).toBeTruthy()
    await click("新しい会話")
    expect(screen.queryByText("元のメンション")).toBeNull()
  })
})
