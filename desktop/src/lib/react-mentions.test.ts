// チャットのメンションの lib（#177 第 4 段）。起動の形と、行の解釈。
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { SpawnDoggiesOptions } from "@/lib/doggies"

const cli = vi.hoisted(() => ({ calls: [] as SpawnDoggiesOptions[], killed: 0, backend: "claude" as string }))
vi.mock("@/lib/doggies", () => ({
  spawnDoggies: async (options: SpawnDoggiesOptions) => {
    cli.calls.push(options)
    return { kill: async () => { cli.killed++ }, terminate: async () => {} }
  },
}))
vi.mock("@/lib/project-settings", () => ({ getProjectSetting: async () => cli.backend }))

import { canReceiveMentions, mentionText, needsUser, runReactWatch, type Mention } from "@/lib/react-mentions"

const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
const mention = (more: Partial<Mention>) => ({ text: "", status: "draft", ...more }) as Mention

beforeEach(() => { cli.calls = []; cli.killed = 0; cli.backend = "claude" })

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

  it("起動した後に止めたらプロセスツリーごと止める", async () => {
    const run = runReactWatch({ repoRoot: "r", projectDir: "/p", onEvent: () => {} })
    await flush()
    run.stop()
    await flush()
    expect(cli.killed).toBe(1)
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
