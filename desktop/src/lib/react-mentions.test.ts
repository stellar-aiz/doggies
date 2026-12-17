// チャットのメンションの lib（#177 第 4・5 段）。起動の形、標準入力の指示（モード・停止）、行の解釈。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { SpawnDoggiesOptions } from "@/lib/doggies"

const cli = vi.hoisted(() => ({
  calls: [] as SpawnDoggiesOptions[], killed: 0, lines: [] as string[], writeFails: false, backend: "claude" as string,
  gate: null as Promise<void> | null,
}))
vi.mock("@/lib/doggies", () => ({
  spawnDoggies: async (options: SpawnDoggiesOptions) => {
    cli.calls.push(options)
    await cli.gate
    return {
      kill: async () => { cli.killed++ },
      terminate: async () => { throw new Error("react watch is not stopped by SIGTERM") },
      writeLine: async (line: string) => { if (cli.writeFails) throw new Error("closed"); cli.lines.push(line) },
    }
  },
}))
vi.mock("@/lib/project-settings", () => ({ getProjectSetting: async () => cli.backend }))

import {
  canReceiveMentions, listMentions, mentionText, MODE_ACK_MS, needsUser, runReactWatch, STOP_GRACE_MS, type Mention,
} from "@/lib/react-mentions"

const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
const mention = (more: Partial<Mention>) => ({ text: "", status: "draft", ...more }) as Mention
const watch = (more: Partial<Parameters<typeof runReactWatch>[0]> = {}) =>
  runReactWatch({ repoRoot: "r", projectDir: "/p", instant: false, onEvent: () => {}, ...more })
const STOP = JSON.stringify({ command: "stop" })
const mode = (instant: boolean) => JSON.stringify({ command: "mode", instant })
/** watch が効いたモードを返す。 */
const ack = (instant: unknown) =>
  cli.calls[0].onEvent({ event: "react_mode", ts: "", level: "info", stage: null, payload: { instant } } as never)

beforeEach(() => { cli.calls = []; cli.killed = 0; cli.lines = []; cli.writeFails = false; cli.backend = "claude"; cli.gate = null })
afterEach(() => { vi.useRealTimers() })

describe("runReactWatch", () => {
  it("watch に --backend を付けず、決めた LLM の鍵だけを渡し、起動の 1 行でモードを渡す", async () => {
    cli.backend = "codex"
    const onStarted = vi.fn()
    watch({ onStarted, instant: true })
    await flush()
    expect(cli.calls[0].args).toEqual(["react", "watch", "--json", "--", "/p"])
    expect(cli.calls[0].secretCapabilities).toEqual(["codex"])
    expect(cli.calls[0].stdinLine).toBe(mode(true))
    expect(onStarted).toHaveBeenCalledWith("codex")
  })

  it("切り替えると 1 行で送り、同じモードなら送らない", async () => {
    const run = watch()
    await flush()
    run.setInstant(false)
    run.setInstant(true)
    run.setInstant(false)
    await flush()
    expect(cli.lines).toEqual([mode(true), mode(false)])
  })

  it("起動の途中で切り替えたら、起動したところで今のモードを送る", async () => {
    let open = () => {}
    cli.gate = new Promise((resolve) => { open = resolve })
    const run = watch()
    await flush()
    run.setInstant(true)
    open()
    await flush()
    expect(cli.calls[0].stdinLine).toBe(mode(false))
    expect(cli.lines).toEqual([mode(true)])
  })

  it("モードを書けなければ、確認モードに戻せないかもしれないので止める", async () => {
    const onModeLost = vi.fn()
    const run = watch({ instant: true, onModeLost })
    await flush()
    cli.writeFails = true
    run.setInstant(false)
    await flush()
    expect(cli.killed).toBe(1)
    expect(onModeLost).toHaveBeenCalledWith("write_failed")
  })

  it("watch が返したモードを知らせる。続けて切り替えたら、最後の返事で知らせる", async () => {
    vi.useFakeTimers()
    const onMode = vi.fn()
    const onEvent = vi.fn()
    const run = watch({ onMode, onEvent })
    await flush()
    ack(false)
    expect(onMode).toHaveBeenLastCalledWith(false)
    run.setInstant(true)
    run.setInstant(false)
    run.setInstant(true)
    await flush()
    ack(true)
    ack(false)
    expect(onMode).toHaveBeenCalledTimes(1)
    ack(true)
    expect(onMode).toHaveBeenLastCalledWith(true)
    expect(onEvent).toHaveBeenCalledTimes(4) // 呼び手にも渡す
    await vi.advanceTimersByTimeAsync(MODE_ACK_MS * 2)
    expect(cli.killed).toBe(0)
  })

  it("返事が来なければ、モードが分からないので止める", async () => {
    vi.useFakeTimers()
    const onModeLost = vi.fn()
    const onMode = vi.fn()
    watch({ instant: true, onModeLost, onMode })
    await flush()
    await vi.advanceTimersByTimeAsync(MODE_ACK_MS - 1)
    expect(cli.killed).toBe(0)
    await vi.advanceTimersByTimeAsync(1)
    expect([cli.killed, onModeLost.mock.calls]).toEqual([1, [["no_reply"]]])
    ack(true) // 止めた後に来た返事では知らせない
    expect(onMode).not.toHaveBeenCalled()
  })

  it.each([
    ["違うモード", [false]],
    ["頼んでいない返事", [true, true]],
    ["真偽でない値", ["yes"]],
  ])("%sが返れば止める", async (_name, replies) => {
    const onModeLost = vi.fn()
    const onMode = vi.fn()
    watch({ instant: true, onModeLost, onMode })
    await flush()
    for (const reply of replies) ack(reply)
    await flush()
    expect([cli.killed, onModeLost.mock.calls]).toEqual([1, [["mismatch"]]])
    expect(onMode.mock.calls.length).toBe(replies.length - 1)
  })

  it("止める間は、返事が来なくても止め方を変えない", async () => {
    vi.useFakeTimers()
    const onModeLost = vi.fn()
    const run = watch({ onModeLost })
    await flush()
    run.stop()
    await vi.advanceTimersByTimeAsync(MODE_ACK_MS)
    expect(onModeLost).not.toHaveBeenCalled()
  })

  it("起動する前に止めたら起動せず、終わりを 1 回知らせる", async () => {
    const onClose = vi.fn()
    watch({ onClose }).stop()
    await flush()
    expect(cli.calls).toHaveLength(0)
    expect(onClose).toHaveBeenCalledWith({ code: null, signal: null })
  })

  it("起動した後に止めたら stop の 1 行で頼み、待っても終わらなければプロセスツリーごと止める", async () => {
    vi.useFakeTimers()
    const run = watch()
    await flush()
    run.stop()
    run.stop()
    run.setInstant(true) // 止めた後は送らない
    await flush()
    expect([cli.lines, cli.killed]).toEqual([[STOP], 0])
    await vi.advanceTimersByTimeAsync(STOP_GRACE_MS - 1)
    expect(cli.killed).toBe(0)
    await vi.advanceTimersByTimeAsync(1)
    expect(cli.killed).toBe(1)
  })

  it("stop の 1 行で終われば、強くは止めない", async () => {
    vi.useFakeTimers()
    const onClose = vi.fn()
    const run = watch({ onClose })
    await flush()
    run.stop()
    await flush()
    cli.calls[0].onClose?.({ code: 0, signal: null })
    await vi.advanceTimersByTimeAsync(STOP_GRACE_MS * 2)
    expect(cli.killed).toBe(0)
    expect(onClose).toHaveBeenCalledWith({ code: 0, signal: null })
  })

  it("stop の 1 行を書けなければ、すぐプロセスツリーごと止める", async () => {
    const run = watch()
    await flush()
    cli.writeFails = true
    run.stop()
    await flush()
    expect(cli.killed).toBe(1)
  })

  it("起動の途中で止めたら、起動できたところで stop の 1 行を送る", async () => {
    let open = () => {}
    cli.gate = new Promise((resolve) => { open = resolve })
    const onStarted = vi.fn()
    const run = watch({ onStarted })
    await flush()
    expect(cli.calls).toHaveLength(1)
    run.stop()
    expect(cli.lines).toEqual([])
    open()
    await flush()
    expect(cli.lines).toEqual([STOP])
    expect(onStarted).not.toHaveBeenCalled()
  })

  it("LLM の設定を読めなければ起動せず、失敗を知らせる", async () => {
    cli.backend = "other"
    const onError = vi.fn()
    watch({ onError })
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
