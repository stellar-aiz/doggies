// チャットのメンションの lib（#177 第 4 段）。起動の形と、行の解釈。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { SpawnDoggiesOptions } from "@/lib/doggies"

const cli = vi.hoisted(() => ({
  calls: [] as SpawnDoggiesOptions[], killed: 0, terminated: 0, terminateFails: false, backend: "claude" as string,
  gate: null as Promise<void> | null,
}))
vi.mock("@/lib/doggies", () => ({
  spawnDoggies: async (options: SpawnDoggiesOptions) => {
    cli.calls.push(options)
    await cli.gate
    return {
      kill: async () => { cli.killed++ },
      terminate: async () => { cli.terminated++; if (cli.terminateFails) throw new Error("not supported") },
    }
  },
}))
vi.mock("@/lib/project-settings", () => ({ getProjectSetting: async () => cli.backend }))

import { canReceiveMentions, listMentions, mentionText, needsUser, runReactWatch, STOP_GRACE_MS, type Mention } from "@/lib/react-mentions"

const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
const mention = (more: Partial<Mention>) => ({ text: "", status: "draft", ...more }) as Mention

beforeEach(() => { cli.calls = []; cli.killed = 0; cli.terminated = 0; cli.terminateFails = false; cli.backend = "claude"; cli.gate = null })
afterEach(() => { vi.useRealTimers() })

describe("runReactWatch", () => {
  it("watch に --backend を付けず、決めた LLM の鍵だけを渡す", async () => {
    cli.backend = "codex"
    const onStarted = vi.fn()
    runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {}, onStarted })
    await flush()
    expect(cli.calls[0].args).toEqual(["react", "watch", "--json", "--", "/p"])
    expect(cli.calls[0].secretCapabilities).toEqual(["codex"])
    expect(onStarted).toHaveBeenCalledWith("codex")
  })

  it("起動する前に止めたら起動せず、終わりを 1 回知らせる", async () => {
    const onClose = vi.fn()
    runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {}, onClose }).stop()
    await flush()
    expect(cli.calls).toHaveLength(0)
    expect(onClose).toHaveBeenCalledWith({ code: null, signal: null })
  })

  it("起動した後に止めたら SIGTERM で頼み、待っても終わらなければプロセスツリーごと止める", async () => {
    vi.useFakeTimers()
    const run = runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {} })
    await flush()
    run.stop()
    run.stop()
    await flush()
    expect([cli.terminated, cli.killed]).toEqual([1, 0])
    await vi.advanceTimersByTimeAsync(STOP_GRACE_MS - 1)
    expect(cli.killed).toBe(0)
    await vi.advanceTimersByTimeAsync(1)
    expect(cli.killed).toBe(1)
  })

  it("SIGTERM で終われば、強くは止めない", async () => {
    vi.useFakeTimers()
    const onClose = vi.fn()
    const run = runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {}, onClose })
    await flush()
    run.stop()
    await flush()
    cli.calls[0].onClose?.({ code: 0, signal: null })
    await vi.advanceTimersByTimeAsync(STOP_GRACE_MS * 2)
    expect(cli.killed).toBe(0)
    expect(onClose).toHaveBeenCalledWith({ code: 0, signal: null })
  })

  it("SIGTERM を送れなければ、すぐプロセスツリーごと止める", async () => {
    cli.terminateFails = true
    const run = runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {} })
    await flush()
    run.stop()
    await flush()
    expect(cli.killed).toBe(1)
  })

  it("起動の途中で止めたら、起動できたところで SIGTERM を送る", async () => {
    let open = () => {}
    cli.gate = new Promise((resolve) => { open = resolve })
    const onStarted = vi.fn()
    const run = runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {}, onStarted })
    await flush()
    expect(cli.calls).toHaveLength(1)
    run.stop()
    expect(cli.terminated).toBe(0)
    open()
    await flush()
    expect(cli.terminated).toBe(1)
    expect(onStarted).not.toHaveBeenCalled()
  })

  it("LLM の設定を読めなければ起動せず、失敗を知らせる", async () => {
    cli.backend = "other"
    const onError = vi.fn()
    runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {}, onError })
    await flush()
    expect(cli.calls).toHaveLength(0)
    expect(onError).toHaveBeenCalledTimes(1)
  })
})

describe("listMentions", () => {
  const list = (errors: unknown[]) => {
    const pending = listMentions("r", "/p")
    return flush().then(() => {
      cli.calls[0].onEvent({ event: "react_listed", payload: { mentions: [mention({ id: "m1" })], errors } } as never)
      return pending
    })
  }

  it("読めない connector があっても、読めた行は返し、読めなかったことを知らせる", async () => {
    const got = await list([{ connector: "other", detail_code: "unsafe_path", message: "x" }])
    expect(got.mentions.map((m) => m.id)).toEqual(["m1"])
    expect(got.unreadable).toBe(true)
  })

  it("チャットの設定をしていない connector は、読めなかったと数えない", async () => {
    const got = await list([{ connector: "other", detail_code: "missing_settings", message: "x" }, { connector: "x", detail_code: "no_connector", message: "x" }])
    expect(got.unreadable).toBe(false)
  })
})

describe("行の解釈", () => {
  it("先頭の宛先 1 つだけを除き、ほかの宛先は残す", () => {
    expect(mentionText(mention({ text: "<@U0ABC>\n<@U0DEF> の期限はいつ？" }))).toBe("<@U0DEF> の期限はいつ？")
    expect(mentionText(mention({ text: "<@U0ABC|doggies> 場所は <@U0DEF> に聞く？" }))).toBe("場所は <@U0DEF> に聞く？")
    expect(mentionText(mention({ text: "<@U0ABC>" }))).toBe("<@U0ABC>")
  })

  it("確認待ちは下書きと、送れたか分からない物だけ", () => {
    const statuses = ["waiting", "answering", "draft", "sending", "sent", "unconfirmed", "failed", "discarded"] as const
    expect(statuses.filter((status) => needsUser(mention({ status })))).toEqual(["draft", "unconfirmed"])
  })

  it("mentions の能力を宣言して入っている connector だけを数える", () => {
    const info = (installed: boolean, provides: string[]) => ({ name: "c", installed, detailCode: null, provides, settings: [] })
    expect(canReceiveMentions([info(true, ["conversations"]), info(false, ["mentions"])])).toBe(false)
    expect(canReceiveMentions([info(true, ["mentions"])])).toBe(true)
  })
})
