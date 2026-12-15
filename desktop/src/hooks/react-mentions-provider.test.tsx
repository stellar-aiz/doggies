// @vitest-environment jsdom
// チャットのメンションの watch（#177 第 4 段）。provider と lib を実物のまま通し、CLI の起動だけを偽の watch に差し替える。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render } from "@testing-library/react"
import { StrictMode, useEffect } from "react"
import type { DoggiesEnvelope, SpawnDoggiesOptions } from "@/lib/doggies"
import type { Mention } from "@/lib/react-mentions"

type Emit = (event: string, payload: unknown) => void
/**
 * `terminated` は stop の 1 行を受けた（偽の watch はそれで終わる）、`killed` はプロセスツリーごと止められた。`lines` は起動の
 * 1 行の後に受けた行。
 */
type FakeWatch = {
  options: SpawnDoggiesOptions; emit: Emit; close: (code: number | null) => void; killed: boolean; terminated: boolean; lines: string[]
}
const cli = vi.hoisted(() => ({
  calls: [] as SpawnDoggiesOptions[],
  watches: [] as FakeWatch[],
  provides: ["mentions"] as string[],
  rows: [] as unknown[] | null,
  errors: [] as unknown[],
  /** 配列のあいだ、react list の結果を止めておく（呼ばれたときの行で、後から出す）。 */
  held: null as null | (() => void)[],
  backend: "claude",
  reply: null as unknown as (emit: Emit, close: (code: number) => void) => void,
  diagnostic: vi.fn(),
  llmChanged: null as null | (() => void),
  projects: [{ name: "ProjA", path: "/proj/a" }, { name: "ProjB", path: "/proj/b" }],
  /** 偽の watch が mode の行に `react_mode` で返事をする（本物と同じ）。偽なら返事をしない。 */
  ackModes: true,
}))
vi.mock("@/lib/doggies", () => ({
  spawnDoggies: async (options: SpawnDoggiesOptions) => {
    cli.calls.push(options)
    const emit: Emit = (event, payload) => options.onEvent({ event, payload } as DoggiesEnvelope)
    let closed = false
    const close = (code: number | null) => { if (!closed) { closed = true; options.onClose?.({ code, signal: code === null ? 9 : null }) } }
    const verb = options.args.slice(0, 2).join(" ")
    if (verb === "react watch") {
      const watch: FakeWatch = { options, emit, close, killed: false, terminated: false, lines: [] }
      cli.watches.push(watch)
      const answer = (line: string) => {
        const row = JSON.parse(line)
        if (row.command === "mode" && cli.ackModes) queueMicrotask(() => emit("react_mode", { instant: row.instant }))
      }
      if (options.stdinLine) answer(options.stdinLine)
      return {
        kill: async () => { watch.killed = true; queueMicrotask(() => close(null)) },
        terminate: async () => { throw new Error("react watch is not stopped by SIGTERM") },
        writeLine: async (line: string) => {
          watch.lines.push(line)
          answer(line)
          if (JSON.parse(line).command === "stop") { watch.terminated = true; queueMicrotask(() => close(0)) }
        },
      }
    }
    if (verb === "react list") {
      const [rows, errors] = [cli.rows, cli.errors]
      const answer = () => { if (rows) emit("react_listed", { mentions: rows, errors }); close(rows && errors.length ? 1 : 0) }
      if (cli.held) cli.held.push(answer)
      else queueMicrotask(answer)
      return { kill: async () => {}, terminate: async () => {}, writeLine: async () => {} }
    }
    queueMicrotask(() => {
      if (verb === "connector list") emit("connectors_listed", { connectors: [{ name: "any-chat", status: "installed", provides: cli.provides }] })
      else if (verb === "react reply") return cli.reply(emit, close)
      close(0)
    })
    return { kill: async () => {}, terminate: async () => {}, writeLine: async () => {} }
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
import { MODE_ACK_MS } from "@/lib/react-mentions"
import { useReactMentions, type ReactMentionsContextType } from "@/hooks/useReactMentions"

const row = (more: Partial<Mention> = {}): Mention => ({
  id: "m1", connector: "any-chat", sha256: "aa", at: new Date().toISOString(), text: "<@U1> 期限はいつ？", request: "期限はいつ？",
  dog: "shepherd", route: "default", thread_messages: 3, status: "draft", question: "期限はいつか", thread_notes: [],
  answer: "14 日です。", sent_text: null, sources: [], reason: null, auto: null, ...more,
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
const live = () => cli.watches.filter((w) => !w.killed && !w.terminated)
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
  cli.held = null
  cli.projects = [{ name: "ProjA", path: "/proj/a" }, { name: "ProjB", path: "/proj/b" }]
  cli.backend = "claude"
  cli.reply = (emit, close) => { emit("react_replied", { id: "m1", status: "sent", reason: null, message: null }); close(0) }
  cli.llmChanged = null
  cli.ackModes = true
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
    expect(records()[0]).toEqual({ event: "react_mentions", mention_action: "started", llm_backend: "claude", auto_restart: false, instant: false })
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
    expect(cli.watches[0]).toMatchObject({ terminated: true, killed: false })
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
    // 最初の状態が届くまで帯は変えない（設定の無い案件で、一瞬「見ています」と出さない）
    expect(state()?.watch).toEqual({ state: "stopped" })
    await act(async () => live()[0].emit("react_status", { state: "not_configured", detail_code: "no_connector", message: null }))
    expect(state()?.watch).toBeNull()
  })

  it("登録から外した案件の watch を止める", async () => {
    const view = mount()
    await pass()
    cli.projects = [{ name: "ProjB", path: "/proj/b" }]
    view.rerender(<ReactMentionsProvider><Probe open={["/proj/a"]} /></ReactMentionsProvider>)
    await pass()
    expect(cli.watches[0].terminated).toBe(true)
    await pass(RESTART_MS * 2)
    expect(cli.watches).toHaveLength(1)
  })

  it("アプリを閉じると watch を止める", async () => {
    const view = mount(["/proj/a", "/proj/b"])
    await pass()
    view.unmount()
    await pass()
    expect(cli.watches.every((w) => w.terminated)).toBe(true)
  })

  it("StrictMode でも、最初に開いた案件の watch を起動する", async () => {
    render(<StrictMode><ReactMentionsProvider><Probe open={["/proj/a"]} /></ReactMentionsProvider></StrictMode>)
    await pass()
    expect(live()).toHaveLength(1)
    expect(live()[0].options.args.at(-1)).toBe("/proj/a")
  })

  it("LLM の設定が変わったら、止めて新しい鍵で起動し直す", async () => {
    mount()
    await pass()
    cli.backend = "codex"
    await act(async () => cli.llmChanged!())
    await pass()
    expect(cli.watches).toHaveLength(2)
    expect(cli.watches[0].terminated).toBe(true)
    expect(cli.watches[1].options.secretCapabilities).toEqual(["codex"])
    expect(live()).toHaveLength(1)
  })
})

describe("即時返答", () => {
  const mode = (instant: boolean) => JSON.stringify({ command: "mode", instant })

  it("起動の 1 行で端末に覚えたモードを渡し、切り替えは動いている watch に 1 行で送って覚える", async () => {
    saved.set("doggies.react-mentions.instant", JSON.stringify(["/proj/b"]))
    mount(["/proj/a", "/proj/b"])
    await pass()
    expect(cli.watches.map((w) => [w.options.args.at(-1), w.options.stdinLine])).toEqual([["/proj/a", mode(false)], ["/proj/b", mode(true)]])
    expect(records().filter((r) => r.mention_action === "started").map((r) => r.instant)).toEqual([false, true])
    expect(ctx.instant).toEqual(["/proj/b"])

    await act(async () => ctx.setInstant("/proj/a", true))
    await act(async () => ctx.setInstant("/proj/a", true))
    await pass()
    expect(cli.watches[0].lines).toEqual([mode(true)])
    expect(JSON.parse(saved.get("doggies.react-mentions.instant")!)).toEqual(["/proj/b", "/proj/a"])
    expect(records().at(-1)).toEqual({ event: "react_mentions", mention_action: "instant_on" })

    await act(async () => ctx.setInstant("/proj/b", false))
    await pass()
    expect(cli.watches[1].lines).toEqual([mode(false)])
    expect(ctx.instant).toEqual(["/proj/a"])
    expect(records().at(-1)).toEqual({ event: "react_mentions", mention_action: "instant_off" })
  })

  it("起動し直した watch にも今のモードを渡す", async () => {
    mount()
    await pass()
    await act(async () => ctx.setInstant("/proj/a", true))
    cli.backend = "codex"
    await act(async () => cli.llmChanged!())
    await pass()
    expect(cli.watches).toHaveLength(2)
    expect(cli.watches[1].options.stdinLine).toBe(mode(true))
  })

  it("帯は watch が返したモードを出す（返事が来るまでは確認モード）", async () => {
    cli.ackModes = false
    saved.set("doggies.react-mentions.instant", JSON.stringify(["/proj/a"]))
    mount()
    await pass()
    expect(ctx.instant).toEqual([])
    await act(async () => cli.watches[0].emit("react_mode", { instant: true }))
    expect(ctx.instant).toEqual(["/proj/a"])
    await act(async () => ctx.setInstant("/proj/a", false))
    expect(ctx.instant).toEqual(["/proj/a"]) // 戻した返事はまだ
    await act(async () => cli.watches[0].emit("react_mode", { instant: false }))
    expect(ctx.instant).toEqual([])
  })

  it("止めている案件は、覚えたモードを出す", async () => {
    saved.set("doggies.react-mentions.instant", JSON.stringify(["/proj/a"]))
    saved.set("doggies.react-mentions.stopped", JSON.stringify(["/proj/a"]))
    mount()
    await pass()
    expect(cli.watches).toHaveLength(0)
    expect(ctx.instant).toEqual(["/proj/a"])
  })

  it("モードの返事が来なければ watch を止め、確認モードにして起動し直す", async () => {
    cli.ackModes = false
    saved.set("doggies.react-mentions.instant", JSON.stringify(["/proj/a"]))
    mount()
    await pass()
    await pass(MODE_ACK_MS)
    expect(cli.watches[0].killed).toBe(true)
    expect(records()).toContainEqual({ event: "react_mentions", mention_action: "mode_lost", mode_reason: "no_reply" })
    expect(JSON.parse(saved.get("doggies.react-mentions.instant")!)).toEqual([])
    expect(ctx.instant).toEqual([])
    cli.ackModes = true
    await pass(RESTART_MS)
    expect(cli.watches).toHaveLength(2)
    expect(cli.watches[1].options.stdinLine).toBe(mode(false))
  })

  it("切り替えを端末に覚えられなければ、止めた案件の一覧とは別の名前で残す", async () => {
    mount()
    await pass()
    vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => { throw new Error("quota") }, removeItem: () => {} })
    await act(async () => ctx.setInstant("/proj/a", true))
    expect(records().slice(-2)).toEqual([
      { event: "react_mentions", mention_action: "instant_save_failed" },
      { event: "react_mentions", mention_action: "instant_on" },
    ])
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
    expect(state()?.watch).toEqual({ state: "exited", restarting: false }) // 最初の状態が届くまで変えない
    await act(async () => cli.watches[2].emit("react_status", { state: "watching", detail_code: null, message: null }))
    expect(state()?.watch).toEqual({ state: "watching" })
  })

  it("起動し直した watch が状態を知らせたら数え直し、間を空けた次の予定外の終わりも 1 回は起動し直す", async () => {
    mount()
    await pass()
    await act(async () => cli.watches[0].close(1))
    await pass(RESTART_MS)
    expect(cli.watches).toHaveLength(2)
    await act(async () => cli.watches[1].emit("react_status", { state: "watching", detail_code: null, message: null }))
    await pass(RESTART_MS * 60)
    await act(async () => cli.watches[1].close(1))
    await pass()
    expect(state()?.watch).toEqual({ state: "exited", restarting: true })
    await pass(RESTART_MS)
    expect(cli.watches).toHaveLength(3)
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

  it("チャットの設定をしていない connector は数えない。読めない connector があっても読めた行は出し、読めなかったことを知らせる", async () => {
    cli.errors = [{ connector: "other", detail_code: "missing_settings", message: "x" }]
    mount()
    await pass()
    expect(state()).toMatchObject({ unreadable: false })
    expect(state()?.mentions).toHaveLength(1)
    cli.rows = [row({ id: "m2" })]
    cli.errors = [{ connector: "other", detail_code: "unsafe_path", message: "x" }]
    await act(async () => ctx.open("/proj/a"))
    await pass()
    expect(state()).toMatchObject({ unreadable: true })
    expect(state()?.mentions.map((m) => m.id)).toEqual(["m2"])
    expect(records().map((r) => r.mention_action)).toContain("list_partial")
  })

  it("一覧そのものを読めなければ、記録して前の一覧を残す", async () => {
    mount()
    await pass()
    cli.rows = null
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

  it("送り始める前に読み始めた一覧と、送っている間に読んだ一覧では、「送っています」を戻さない", async () => {
    cli.reply = () => {}
    mount()
    await pass()
    cli.held = []
    await act(async () => ctx.open("/proj/a")) // 送る前に読み始めた一覧（行は draft）
    await act(async () => ctx.act("/proj/a", row(), "send", "文"))
    await act(async () => cli.watches[0].emit("react_answering", { id: "m2", dog: "shepherd" })) // 送っている間に読み始めた一覧
    expect(state()?.mentions[0].status).toBe("sending")
    const held = cli.held
    cli.held = null
    await act(async () => { for (const answer of held) answer() })
    await pass()
    expect(state()?.mentions[0]).toMatchObject({ status: "sending", sent_text: "文" })
  })

  it("断られて一覧も読めなければ、元の状態に戻し CLI の文を出す（要確認にしない）", async () => {
    mount()
    await pass()
    cli.rows = null
    cli.reply = (emit, close) => { emit("react_replied", { id: "m1", status: "draft", reason: "changed", message: "メンションが変わりました" }); close(1) }
    await act(async () => ctx.act("/proj/a", row(), "send", "文"))
    await pass()
    expect(state()?.mentions[0].status).toBe("draft")
    expect(state()?.errors.m1).toBe("メンションが変わりました")
  })

  it("CLI が要確認と返して一覧も読めなければ、要確認にする", async () => {
    mount()
    await pass()
    cli.rows = null
    cli.reply = (emit, close) => { emit("react_replied", { id: "m1", status: "unconfirmed", reason: "delivery_unknown", message: "x" }); close(1) }
    await act(async () => ctx.act("/proj/a", row(), "send", "文"))
    await pass()
    expect(state()?.mentions[0].status).toBe("unconfirmed")
    expect(state()?.errors.m1).toBeUndefined()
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
