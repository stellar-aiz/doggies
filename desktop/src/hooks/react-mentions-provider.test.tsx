// @vitest-environment jsdom
// チャットのメンションの watch（#177 第 4 段）。provider と lib を実物のまま通し、CLI の起動だけを偽の watch に差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render } from "@testing-library/react"
import { useEffect } from "react"
import type { DoggiesEnvelope, SpawnDoggiesOptions } from "@/lib/doggies"
import type { Mention } from "@/lib/react-mentions"

type Emit = (event: string, payload: unknown) => void
type FakeWatch = { options: SpawnDoggiesOptions; emit: Emit; close: (code: number | null) => void; killed: boolean }
const cli = vi.hoisted(() => ({
  calls: [] as SpawnDoggiesOptions[],
  watches: [] as FakeWatch[],
  provides: ["mentions"] as string[],
  rows: [] as unknown[] | null,
  errors: [] as unknown[],
  backend: "claude",
  reply: null as unknown as (emit: Emit, close: (code: number) => void) => void,
  diagnostic: vi.fn(),
  llmChanged: null as null | (() => void),
  projects: [{ name: "ProjA", path: "/proj/a" }, { name: "ProjB", path: "/proj/b" }],
}))
vi.mock("@/lib/doggies", () => ({
  spawnDoggies: async (options: SpawnDoggiesOptions) => {
    cli.calls.push(options)
    const emit: Emit = (event, payload) => options.onEvent({ event, payload } as DoggiesEnvelope)
    let closed = false
    const close = (code: number | null) => { if (!closed) { closed = true; options.onClose?.({ code, signal: code === null ? 9 : null }) } }
    const verb = options.args.slice(0, 2).join(" ")
    if (verb === "react watch") {
      const watch: FakeWatch = { options, emit, close, killed: false }
      cli.watches.push(watch)
      return { kill: async () => { watch.killed = true; queueMicrotask(() => close(null)) }, terminate: async () => {} }
    }
    queueMicrotask(() => {
      if (verb === "connector list") emit("connectors_listed", { connectors: [{ name: "any-chat", status: "installed", provides: cli.provides }] })
      else if (verb === "react list") { if (cli.rows) emit("react_listed", { mentions: cli.rows, errors: cli.errors }) }
      else if (verb === "react reply") return cli.reply(emit, close)
      close(0)
    })
    return { kill: async () => {}, terminate: async () => {} }
  },
}))
vi.mock("@/lib/project-settings", () => ({ getProjectSetting: async () => cli.backend }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: cli.diagnostic, appendAppLog: async () => {} }))
vi.mock("@/hooks/useProjects", () => ({ useProjects: () => ({ projects: cli.projects }) }))
vi.mock("@tauri-apps/api/event", () => ({
  listen: async (name: string, handler: () => void) => {
    if (name === "llm-backend-changed") cli.llmChanged = handler
    return () => {}
  },
}))

import { ReactMentionsProvider, RESTART_MS } from "@/hooks/react-mentions-provider"
import { useReactMentions, type ReactMentionsContextType } from "@/hooks/useReactMentions"

const row = (more: Partial<Mention> = {}): Mention => ({
  id: "m1", connector: "any-chat", sha256: "aa", at: new Date().toISOString(), text: "<@U1> 期限はいつ？", request: "期限はいつ？",
  dog: "shepherd", route: "default", thread_messages: 3, status: "draft", question: "期限はいつか", thread_notes: [],
  answer: "14 日です。", sent_text: null, sources: [], reason: null, ...more,
})

let ctx: ReactMentionsContextType
function Probe({ open }: { open: string[] }) {
  const value = useReactMentions()!
  useEffect(() => { ctx = value })
  const { open: openProject } = value
  useEffect(() => { for (const dir of open) openProject(dir) }, [open, openProject])
  return null
}
const mount = (open: string[] = ["/proj/a"]) => render(<ReactMentionsProvider><Probe open={open} /></ReactMentionsProvider>)
const pass = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const of = (verb: string) => cli.calls.filter((c) => c.args.slice(0, 2).join(" ") === verb)
const live = () => cli.watches.filter((w) => !w.killed)
const records = () => cli.diagnostic.mock.calls.map(([f]) => f).filter((f) => f.event === "react_mentions")
const state = (dir = "/proj/a") => ctx.projects[dir]

const saved = new Map<string, string>()
beforeEach(() => {
  vi.useFakeTimers({ now: new Date("2026-12-15T12:00:00Z") })
  saved.clear()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => saved.get(k) ?? null, setItem: (k: string, v: string) => void saved.set(k, v), removeItem: (k: string) => void saved.delete(k),
  })
  cli.calls = []
  cli.watches = []
  cli.provides = ["mentions", "notification"]
  cli.rows = [row()]
  cli.errors = []
  cli.backend = "claude"
  cli.reply = (emit, close) => { emit("react_replied", { id: "m1", status: "sent", reason: null, message: null }); close(0) }
  cli.llmChanged = null
  cli.diagnostic.mockClear()
})
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe("起動と停止", () => {
  it("開いた案件に watch を 1 つ起動し、LLM の鍵を渡す。開き直しても 2 つ目は起動しない", async () => {
    mount()
    await pass()
    expect(cli.watches).toHaveLength(1)
    expect(cli.watches[0].options.args).toEqual(["react", "watch", "--json", "--", "/proj/a"])
    expect(cli.watches[0].options.secretCapabilities).toEqual(["claude"])
    expect(of("react list")).toHaveLength(1)
    expect(records()[0]).toEqual({ event: "react_mentions", mention_action: "started", llm_backend: "claude", auto_restart: false })
    await act(async () => ctx.open("/proj/a"))
    await pass()
    expect(cli.watches).toHaveLength(1)
    expect(of("react list")).toHaveLength(2) // 開くたびに一覧は読み直す
  })

  it("案件を切り替えても、開いた案件の watch は動き続ける", async () => {
    mount(["/proj/a", "/proj/b"])
    await pass()
    expect(live().map((w) => w.options.args.at(-1))).toEqual(["/proj/a", "/proj/b"])
  })

  it("メンションを受け取れる connector が無ければ起動せず、次に開いたときに確かめ直す", async () => {
    cli.provides = ["notification"]
    mount()
    await pass()
    expect(cli.watches).toHaveLength(0)
    expect(state()).toBeUndefined()
    cli.provides = ["mentions"]
    await act(async () => ctx.open("/proj/a"))
    await pass()
    expect(cli.watches).toHaveLength(1)
  })

  it("止めると watch を止めて覚え、開き直しても起動しない。再開で起動する", async () => {
    const view = mount()
    await pass()
    await act(async () => ctx.setStopped("/proj/a", true))
    await pass()
    expect(cli.watches[0].killed).toBe(true)
    expect(state()?.watch).toEqual({ state: "stopped" })
    expect(records().map((r) => r.mention_action)).toEqual(["started", "stopped", "exited"])
    expect(records().at(-1)).toMatchObject({ expected: true })
    await pass(RESTART_MS * 3)
    expect(cli.watches).toHaveLength(1)

    view.unmount()
    mount()
    await pass()
    expect(cli.watches).toHaveLength(1)
    expect(state()?.watch).toEqual({ state: "stopped" })
    expect(state()?.mentions).toHaveLength(1) // 止めていても一覧は見られる
    await act(async () => ctx.setStopped("/proj/a", false))
    await pass()
    expect(live()).toHaveLength(1)
    expect(records().map((r) => r.mention_action)).toContain("resumed")
  })

  it("登録から外した案件の watch を止める", async () => {
    const view = mount()
    await pass()
    cli.projects = [{ name: "ProjB", path: "/proj/b" }]
    view.rerender(<ReactMentionsProvider><Probe open={["/proj/a"]} /></ReactMentionsProvider>)
    await pass()
    expect(cli.watches[0].killed).toBe(true)
    await pass(RESTART_MS * 2)
    expect(cli.watches).toHaveLength(1)
    cli.projects = [{ name: "ProjA", path: "/proj/a" }, { name: "ProjB", path: "/proj/b" }]
  })

  it("アプリを閉じると watch を止める", async () => {
    const view = mount(["/proj/a", "/proj/b"])
    await pass()
    view.unmount()
    await pass()
    expect(cli.watches.every((w) => w.killed)).toBe(true)
  })

  it("LLM の設定が変わったら、止めて新しい鍵で起動し直す", async () => {
    mount()
    await pass()
    cli.backend = "codex"
    await act(async () => cli.llmChanged!())
    await pass()
    expect(cli.watches).toHaveLength(2)
    expect(cli.watches[0].killed).toBe(true)
    expect(cli.watches[1].options.secretCapabilities).toEqual(["codex"])
    expect(live()).toHaveLength(1)
  })
})

describe("予定外の終わり", () => {
  it("1 分後に 1 回だけ起動し直し、続けて落ちたら「再開」まで起動しない", async () => {
    mount()
    await pass()
    cli.watches[0].emit("react_status", { state: "watching", detail_code: null, message: null })
    await act(async () => cli.watches[0].close(1))
    await pass()
    expect(state()?.watch).toEqual({ state: "exited", restarting: true })
    expect(records().at(-1)).toMatchObject({ mention_action: "exited", expected: false, state: "watching", code: 1 })
    await pass(RESTART_MS - 1)
    expect(cli.watches).toHaveLength(1)
    await pass(1)
    expect(cli.watches).toHaveLength(2)
    expect(records().at(-1)).toMatchObject({ mention_action: "started", auto_restart: true })

    await act(async () => cli.watches[1].close(1))
    await pass(RESTART_MS * 10)
    expect(cli.watches).toHaveLength(2)
    expect(state()?.watch).toEqual({ state: "exited", restarting: false })
    await act(async () => ctx.open("/proj/a")) // 開き直しても起動しない
    await pass()
    expect(cli.watches).toHaveLength(2)

    await act(async () => ctx.setStopped("/proj/a", false))
    await pass()
    expect(cli.watches).toHaveLength(3)
    expect(state()?.watch).toEqual({ state: "watching" })
  })

  it("起動できなかった（鍵が無いなど）ときも、予定外の終わりとして扱う", async () => {
    cli.backend = "unknown"
    mount()
    await pass()
    expect(cli.watches).toHaveLength(0)
    expect(state()?.watch).toEqual({ state: "exited", restarting: true })
    expect(records().at(-1)).toMatchObject({ mention_action: "exited", expected: false, code: null })
  })
})

describe("状態と一覧", () => {
  it("watch の状態を見え方に変える。設定をしていない案件は何も出さない", async () => {
    mount()
    await pass()
    const [watch] = cli.watches
    const status = (state: string, message: string | null = null) => act(async () => watch.emit("react_status", { state, detail_code: "x", message }))
    await status("not_configured")
    expect(state()?.watch).toBeNull()
    await status("busy")
    expect(state()?.watch).toEqual({ state: "busy" })
    await status("blocked", "ID を入れてください")
    expect(state()?.watch).toEqual({ state: "blocked", message: "ID を入れてください" })
    await status("retrying")
    expect(state()?.watch).toMatchObject({ state: "retrying" })
    await status("watching")
    expect(state()?.watch).toEqual({ state: "watching" })
  })

  it("受け取り・答え始め・下書きの行で一覧を読み直し、終わりの記録に件数を残す", async () => {
    mount()
    await pass()
    const [watch] = cli.watches
    const lists = () => of("react list").length
    const before = lists()
    cli.rows = [row({ status: "waiting", answer: null })]
    await act(async () => watch.emit("react_received", { connector: "any-chat", received: 2 }))
    await pass()
    expect(state()?.mentions[0].status).toBe("waiting")
    await act(async () => watch.emit("react_answering", { id: "m1", dog: "shepherd" }))
    cli.rows = [row()]
    await act(async () => watch.emit("react_drafted", { id: "m1", connector: "any-chat", dog: "shepherd", status: "draft", reason: null }))
    await act(async () => watch.emit("react_drafted", { id: "m2", connector: "any-chat", dog: "shepherd", status: "failed", reason: "timeout" }))
    await pass()
    expect(lists()).toBe(before + 4)
    expect(state()?.mentions[0].status).toBe("draft")
    await act(async () => ctx.setStopped("/proj/a", true))
    await pass()
    expect(records().at(-1)).toMatchObject({ mention_action: "exited", received_count: 2, drafted_count: 1, failed_count: 1 })
    expect(JSON.stringify(records())).not.toContain("any-chat")
  })

  it("チャットの設定をしていない connector は一覧の失敗にしない。ほかの失敗は記録して前の一覧を残す", async () => {
    cli.errors = [{ connector: "other", detail_code: "missing_settings", message: "x" }]
    mount()
    await pass()
    expect(state()?.mentions).toHaveLength(1)
    cli.rows = []
    cli.errors = [{ connector: "any-chat", detail_code: "unsafe_path", message: "x" }]
    await act(async () => ctx.open("/proj/a"))
    await pass()
    expect(state()?.mentions).toHaveLength(1)
    expect(records().map((r) => r.mention_action)).toContain("list_failed")
  })
})

describe("送る", () => {
  it("文を標準入力で渡し、argv に載せない。記録は動作と結果と時間だけ", async () => {
    mount()
    await pass()
    cli.rows = [row({ status: "sent", sent_text: "直した\n文" })]
    await act(async () => ctx.act("/proj/a", row(), "send", "直した\n文"))
    await pass()
    const [sent] = of("react reply")
    expect(sent.args).toEqual(["react", "reply", "--connector", "any-chat", "--sha256", "aa", "--action", "send", "--json", "--", "/proj/a", "m1"])
    expect(JSON.parse(sent.stdinLine!)).toEqual({ text: "直した\n文" })
    expect(sent.secretCapabilities).toEqual([])
    expect(state()?.mentions[0].status).toBe("sent")
    expect(records().at(-1)).toEqual({ event: "react_mentions", mention_action: "replied", reply_action: "send", ok: true, duration_ms: expect.any(Number) })
  })

  it("送っている間に続けて押しても、2 回目は送らない", async () => {
    cli.reply = () => {}
    mount()
    await pass()
    await act(async () => ctx.act("/proj/a", row(), "send", "文"))
    await act(async () => ctx.act("/proj/a", row(), "send", "文"))
    await pass()
    expect(of("react reply")).toHaveLength(1)
    expect(state()?.mentions[0].status).toBe("sending")
  })

  it("断られたら CLI の文を出す。送った後に一覧を読めなければ要確認にする", async () => {
    cli.reply = (emit, close) => { emit("react_replied", { id: "m1", status: null, reason: "url", message: "URL が入っています" }); close(1) }
    mount()
    await pass()
    await act(async () => ctx.act("/proj/a", row(), "send", "https://example.com"))
    await pass()
    expect(state()?.errors.m1).toBe("URL が入っています")
    cli.rows = null
    cli.reply = (_emit, close) => close(1)
    await act(async () => ctx.act("/proj/a", row(), "send", "文"))
    await pass()
    expect(state()?.mentions[0].status).toBe("unconfirmed")
  })
})
