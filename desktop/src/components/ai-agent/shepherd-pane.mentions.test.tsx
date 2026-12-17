// @vitest-environment jsdom
// チャットのメンションの確認（#177 第 4 段）。Shepherd の画面・ReactMentionsProvider・lib を実物のまま通し、CLI の起動と
// 会議のセッションだけを差し替える。AC-3（押すまで送らない・直した文が送られる）と AC-16（会議中に確認を開閉しても録音が
// 続き、会議の画面に戻る）を押さえる。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react"
import type { DoggiesEnvelope, SpawnDoggiesOptions } from "@/lib/doggies"
import type { Mention } from "@/lib/react-mentions"
import type { ListenSession } from "@/hooks/useListenSession"

const PROJECT = "/proj/a"
type Emit = (event: string, payload: unknown) => void
const cli = vi.hoisted(() => ({
  calls: [] as SpawnDoggiesOptions[],
  watches: [] as { emit: Emit; stopped: boolean; first: string | undefined; lines: string[] }[],
  rows: [] as unknown[],
  errors: [] as unknown[],
  reply: null as unknown as (emit: Emit, close: (code: number) => void) => void,
  session: null as ListenSession | null,
  stop: vi.fn(),
  kill: vi.fn(),
}))
vi.mock("@/lib/doggies", () => ({
  spawnDoggies: async (options: SpawnDoggiesOptions) => {
    cli.calls.push(options)
    const emit: Emit = (event, payload) => options.onEvent({ event, payload } as DoggiesEnvelope)
    const close = (code: number | null) => options.onClose?.({ code, signal: null })
    const verb = options.args.slice(0, 2).join(" ")
    if (verb === "react watch") {
      const watch = { emit, stopped: false, first: options.stdinLine, lines: [] as string[] }
      cli.watches.push(watch)
      // 本物と同じく、mode の行に効いたモードを返す
      const answer = (line: string) => {
        const row = JSON.parse(line)
        if (row.command === "mode") queueMicrotask(() => emit("react_mode", { instant: row.instant }))
      }
      if (options.stdinLine) answer(options.stdinLine)
      return {
        kill: async () => { watch.stopped = true; close(null) },
        terminate: async () => {},
        writeLine: async (line: string) => {
          watch.lines.push(line)
          answer(line)
          if (JSON.parse(line).command === "stop") { watch.stopped = true; close(0) }
        },
      }
    }
    queueMicrotask(() => {
      if (verb === "connector list") emit("connectors_listed", { connectors: [{ name: "any-chat", status: "installed", provides: ["mentions"] }] })
      else if (verb === "react list") emit("react_listed", { mentions: cli.rows, errors: cli.errors })
      else if (verb === "react reply") return cli.reply(emit, close)
      close(0)
    })
    return { kill: async () => {}, terminate: async () => {}, writeLine: async () => {} }
  },
}))
vi.mock("@/lib/project-settings", () => ({ getProjectSetting: async () => "claude" }))
vi.mock("@tauri-apps/api/event", () => ({ listen: async () => () => {} }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: vi.fn(async () => {}), recordAppDiagnostic: vi.fn() }))
vi.mock("@/lib/user-settings", () => ({
  getTranscriptionInUse: vi.fn(async () => []),
  getDelayedTranscription: vi.fn(async () => ({ minutes: 0, maxMinutes: 60 })),
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: PROJECT }),
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))
vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({ states: { shepherd: { phase: "completed", assets: {} } }, consentGiven: true, giveConsent: vi.fn() }),
}))
vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({
    sessions: cli.session ? { [cli.session.id]: cli.session } : {},
    liveSession: cli.session?.phase === "live" ? cli.session : null,
    start: vi.fn(), stop: cli.stop, kill: cli.kill, background: vi.fn(), clear: vi.fn(),
  }),
}))
vi.mock("@/hooks/useProjects", () => ({ useProjects: () => ({ projects: [{ name: "ProjA", path: PROJECT }] }) }))
vi.mock("@/hooks/useDobermanChat", () => ({ useDobermanChat: () => ({ jobs: {} }) }))
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
vi.mock("@/lib/shepherd", () => ({
  runShepherdLead: vi.fn(), runRegenerateMinutes: vi.fn(), runIngest: vi.fn(), listRecordings: vi.fn(async () => []), DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    listMinutes: vi.fn(async () => []),
    listMinutesDir: vi.fn(async () => ({ folders: [], minutes: [] })),
    readProjectFile: vi.fn(async () => ""),
    writeProjectFile: vi.fn(async () => {}),
  })
})
vi.mock("@/components/markdown-preview-dialog", () => ({
  MarkdownPreviewDialog: ({ relPath, readOnly }: { relPath: string; readOnly?: boolean }) => <p>preview {relPath} {String(readOnly)}</p>,
}))
vi.mock("@/components/ai-agent/model-badge", () => ({ ModelBadge: () => null }))
vi.mock("@/components/ai-agent/shepherd-live-chat", () => ({ ShepherdLiveChat: () => null }))

import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { ReactMentionsProvider } from "@/hooks/react-mentions-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"

window.HTMLElement.prototype.scrollIntoView = vi.fn()

const row = (more: Partial<Mention> = {}): Mention => ({
  id: "m1", connector: "any-chat", sha256: "aa", at: "2026-12-15T16:43:00+09:00", text: "<@U1> 初稿の期限はいつ？", request: "初稿の期限はいつ？",
  dog: "shepherd", route: "default", thread_messages: 4, status: "draft", question: "初稿の期限はいつですか？",
  thread_notes: ["初稿は 15 日までという発言がある"], answer: "初稿の期限は 12/14 です。", sent_text: null,
  sources: ["1_Communication/Minutes/a.md"], reason: null, auto: null, ...more,
})
const meeting = (phase: ListenSession["phase"]): ListenSession => ({
  id: "listen-1", projectDir: PROJECT, projectName: "ProjA", phase, liveStatus: "listening",
  audioInputs: { onsite: "active" }, audioInputAt: { onsite: Date.now() }, statusLine: null, errorMsg: null, transcript: [],
  rootQuestion: null, startedAt: Date.now(), stopRequested: false, minutes: null, processExited: false, warnings: [],
  postStep: phase === "post" ? "transcription" : undefined,
} as ListenSession)

const flush = () => act(async () => { for (let i = 0; i < 10; i++) await Promise.resolve() })
const click = async (el: HTMLElement) => { await act(async () => { fireEvent.click(el) }); await flush() }
const replies = () => cli.calls.filter((c) => c.args.slice(0, 2).join(" ") === "react reply")
const dialog = () => screen.getByRole("dialog")

async function renderPane() {
  const view = render(
    <PaneLayoutProvider><WorkspaceFocusProvider><MinutesJobProvider><PostMeetingExtrasProvider><MinutesCorrectChatProvider>
      <ReactMentionsProvider><ShepherdPane /></ReactMentionsProvider>
    </MinutesCorrectChatProvider></PostMeetingExtrasProvider></MinutesJobProvider></WorkspaceFocusProvider></PaneLayoutProvider>,
  )
  await flush()
  return view
}

beforeEach(() => {
  cli.calls = []
  cli.watches = []
  cli.rows = [row(), row({ id: "m2", sha256: "bb", at: "2026-12-15T14:05:00+09:00", text: "<@U1> 会場はどこ？", status: "unconfirmed", sent_text: "本社です。" })]
  cli.errors = []
  cli.reply = (emit, close) => { emit("react_replied", { id: "m1", status: "sent", reason: null, message: null }); close(0) }
  cli.session = null
  cli.stop.mockClear()
  cli.kill.mockClear()
})
afterEach(() => cleanup())

describe("会議の前", () => {
  it("議事録の一覧の上にメンションの一覧を、開始カードの下に帯を出す", async () => {
    await renderPane()
    expect(cli.watches).toHaveLength(1)
    await act(async () => cli.watches[0].emit("react_status", { state: "watching", detail_code: null, message: null }))
    const list = screen.getByRole("region", { name: "メンション" })
    expect(within(list).getByLabelText("確認待ち 2 件")).toBeTruthy()
    expect(within(list).getByText("初稿の期限はいつ？")).toBeTruthy()
    expect(screen.getByRole("region", { name: "メンションの見張り" }).textContent).toContain("メンションを見ています")
  })

  it("読めなかったチャットがあれば、読めた分を出し、一覧の上に知らせる（connector の名前は出さない）", async () => {
    cli.rows = [row()]
    cli.errors = [{ connector: "other-chat", detail_code: "unsafe_path", message: "other-chat を読めません" }]
    await renderPane()
    const list = screen.getByRole("region", { name: "メンション" })
    expect(within(list).getByRole("status").textContent).toBe("読めなかったチャットがあります。そのチャットのメンションは出ていません。")
    expect(within(list).getByText("初稿の期限はいつ？")).toBeTruthy()
    expect(list.textContent).not.toContain("other-chat")
  })

  it("チャットの設定をしていない案件には帯を出さない", async () => {
    cli.rows = []
    await renderPane()
    await act(async () => cli.watches[0].emit("react_status", { state: "not_configured", detail_code: "missing_settings", message: null }))
    expect(screen.queryByRole("region", { name: "メンションの見張り" })).toBeNull()
    expect(screen.queryByRole("region", { name: "メンション" })).toBeNull()
  })

  it("止めると帯が「再開」に変わり、watch を止める", async () => {
    localStorage.removeItem("doggies.react-mentions.stopped")
    await renderPane()
    await act(async () => cli.watches[0].emit("react_status", { state: "watching", detail_code: null, message: null }))
    await click(screen.getByRole("button", { name: "止める" }))
    expect(cli.watches[0].stopped).toBe(true)
    expect(screen.getByText("メンションを見ていません")).toBeTruthy()
    await click(screen.getByRole("button", { name: "再開" }))
    expect(cli.watches.filter((w) => !w.stopped)).toHaveLength(1)
    localStorage.removeItem("doggies.react-mentions.stopped")
  })
})

describe("即時返答（第 5 段）", () => {
  const mode = (instant: boolean) => JSON.stringify({ command: "mode", instant })
  afterEach(() => localStorage.removeItem("doggies.react-mentions.instant"))

  it("「すぐ返信する」は、全員に見えることを示してもう一度押したときだけ切り替える。戻すときは聞かない", async () => {
    await renderPane()
    expect(cli.watches[0].first).toBe(mode(false))
    await act(async () => cli.watches[0].emit("react_status", { state: "watching", detail_code: null, message: null }))
    const tab = screen.getByRole("tab", { name: "すぐ返信する" })
    await act(async () => { fireEvent.mouseDown(tab, { button: 0 }) })
    await flush()
    const ask = screen.getByRole("alertdialog")
    expect(ask.textContent).toContain("案件の資料の内容が、チャンネルの全員に見えます。")
    await click(within(ask).getByRole("button", { name: "キャンセル" }))
    expect(cli.watches[0].lines).toEqual([])

    await act(async () => { fireEvent.mouseDown(screen.getByRole("tab", { name: "すぐ返信する" }), { button: 0 }) })
    await flush()
    await click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "すぐ返信にする" }))
    expect(cli.watches[0].lines).toEqual([mode(true)])
    expect(screen.getByRole("region", { name: "メンションの見張り" }).textContent).toContain("メンションにすぐ返信しています")

    await act(async () => { fireEvent.mouseDown(screen.getByRole("tab", { name: "確かめてから送る" }), { button: 0 }) })
    await flush()
    expect(screen.queryByRole("alertdialog")).toBeNull()
    expect(cli.watches[0].lines).toEqual([mode(true), mode(false)])
  })

  it("自動で送った行と、確認に回した行とその理由を出す", async () => {
    localStorage.setItem("doggies.react-mentions.instant", JSON.stringify([PROJECT]))
    cli.rows = [
      row({ id: "m1", status: "sent", auto: "sent", sent_text: "初稿の期限は 12/14 です。" }),
      row({ id: "m2", sha256: "bb", at: "2026-12-15T14:05:00+09:00", text: "<@U1> 会場はどこ？", auto: "too_late" }),
    ]
    await renderPane()
    expect(cli.watches[0].first).toBe(mode(true))
    const list = screen.getByRole("region", { name: "メンション" })
    expect(list.textContent).toContain("自動で送信済み")
    expect(list.textContent).toContain("確認に回しました")
    await click(within(list).getByText("会場はどこ？"))
    expect(within(dialog()).getByRole("status").textContent).toBe(
      "自動では送らず、確認に回しました。メンションから 10 分を過ぎてから、下書きができました。")
    await click(within(dialog()).getByText("初稿の期限はいつ？"))
    expect(within(dialog()).getByText("自動で送った返信")).toBeTruthy()
  })
})

describe("確認と送信（AC-3）", () => {
  const openFirst = async () => {
    await renderPane()
    await click(within(screen.getByRole("region", { name: "メンション" })).getByText("初稿の期限はいつ？"))
  }

  it("押すまで送らず、直した文を改行ごと標準入力で渡す", async () => {
    await openFirst()
    expect(within(dialog()).getByText("シェパードが読み取った質問")).toBeTruthy()
    expect(within(dialog()).getByText("初稿は 15 日までという発言がある")).toBeTruthy()
    expect(replies()).toHaveLength(0)
    fireEvent.change(within(dialog()).getByRole("textbox"), { target: { value: "直した 1 行目\n2 行目" } })
    expect(replies()).toHaveLength(0)
    cli.rows = [row({ status: "sent", sent_text: "直した 1 行目\n2 行目" })]
    await click(within(dialog()).getByRole("button", { name: "スレッドに送る" }))
    const [sent] = replies()
    expect(sent.args).toEqual(["react", "reply", "--connector", "any-chat", "--sha256", "aa", "--action", "send", "--json", "--", PROJECT, "m1"])
    expect(JSON.parse(sent.stdinLine!)).toEqual({ text: "直した 1 行目\n2 行目" })
    expect(within(dialog()).getByText("送った返信")).toBeTruthy()
    expect(within(dialog()).queryByRole("button", { name: "スレッドに送る" })).toBeNull()
  })

  it("「返信しない」は文を送らない", async () => {
    await openFirst()
    await click(within(dialog()).getByRole("button", { name: "返信しない" }))
    const [discard] = replies()
    expect([discard.args[7], discard.stdinLine]).toEqual(["discard", undefined])
  })

  it("断られたら理由を出し、閉じて開き直しても直した文を残す", async () => {
    cli.reply = (emit, close) => { emit("react_replied", { id: "m1", status: null, reason: "url", message: "URL が入っています" }); close(1) }
    await openFirst()
    fireEvent.change(within(dialog()).getByRole("textbox"), { target: { value: "https://example.com" } })
    await click(within(dialog()).getByRole("button", { name: "スレッドに送る" }))
    expect(within(dialog()).getByRole("alert").textContent).toBe("URL が入っています")
    await click(within(dialog()).getByRole("button", { name: "閉じる" }))
    expect(screen.queryByRole("dialog")).toBeNull()
    await click(within(screen.getByRole("region", { name: "メンション" })).getByText("初稿の期限はいつ？"))
    expect((within(dialog()).getByRole("textbox") as HTMLTextAreaElement).value).toBe("https://example.com")
  })

  it("送れたか分からなければ自動で送り直さず、利用者が選ぶ。ダイアログの一覧で別の件に移れる", async () => {
    await openFirst()
    await click(within(within(dialog()).getByRole("region", { name: "メンション" })).getByText("会場はどこ？"))
    expect(replies()).toHaveLength(0)
    await click(within(dialog()).getByRole("button", { name: "届いていないので、もう一度送る" }))
    await click(within(dialog()).getByRole("button", { name: "届いていた" }))
    const [resend, delivered] = replies()
    expect([resend.args[7], JSON.parse(resend.stdinLine!).text]).toEqual(["resend", "本社です。"])
    expect([delivered.args[7], delivered.stdinLine]).toEqual(["delivered", undefined])
  })

  it("根拠のファイルは読むだけで開く", async () => {
    await openFirst()
    await click(within(dialog()).getByRole("button", { name: "1_Communication/Minutes/a.md" }))
    expect(screen.getByText("preview 1_Communication/Minutes/a.md true")).toBeTruthy()
  })
})

describe("会議中（AC-16）", () => {
  it("確認待ちの件数と最新の依頼を 1 行で出し、押すと確認を重ねて開く。閉じても録音は止まらず、会議の画面に戻る", async () => {
    cli.session = meeting("live")
    await renderPane()
    const line = screen.getByRole("button", { name: /確認待ちのメンション/ })
    expect(line.textContent).toContain("2")
    expect(line.textContent).toContain("初稿の期限はいつ？")
    await click(line)
    expect(within(dialog()).getByText("録音は続いています")).toBeTruthy()
    expect(within(dialog()).getByRole("textbox")).toBeTruthy()

    await click(within(dialog()).getByRole("button", { name: "閉じる" }))
    expect(screen.queryByRole("dialog")).toBeNull()
    await click(screen.getByRole("button", { name: /確認待ちのメンション/ }))
    await act(async () => { fireEvent.keyDown(dialog(), { key: "Escape" }) })
    await flush()
    expect(screen.queryByRole("dialog")).toBeNull()

    expect(cli.stop).not.toHaveBeenCalled()
    expect(cli.kill).not.toHaveBeenCalled()
    expect(screen.getByRole("button", { name: "終了" })).toBeTruthy()
    expect(cli.watches.every((w) => !w.stopped)).toBe(true)
  })

  it("確認待ちが無ければ 1 行を出さない", async () => {
    cli.rows = [row({ status: "sent", sent_text: "x" })]
    cli.session = meeting("live")
    await renderPane()
    expect(screen.queryByRole("button", { name: /確認待ちのメンション/ })).toBeNull()
  })

  it("会議の後の処理中も 1 行を出す", async () => {
    cli.session = meeting("post")
    await renderPane()
    expect(screen.getByRole("button", { name: /確認待ちのメンション/ })).toBeTruthy()
  })
})
