// @vitest-environment jsdom
// 議事録メンテの走行中ターンの寿命は provider が持つ（#1999）。
//
// 主眼は「購読側がアンマウントされても犬が死なない」ことである。#1999 以前は
// minutes-correct-chat.tsx の effect cleanup が cancel を呼んでいたため、← 戻る・録音を
// 開く・プロジェクト切替・会議開始のいずれでも走行中ターンが SIGKILL されていた。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen } from "@testing-library/react"
import { MinutesCorrectChatProvider } from "./minutes-correct-chat-provider"
import { conversationId, useMinutesCorrectChat } from "@/hooks/useMinutesCorrectChat"

type TurnReply = { sessionId: string; text: string; minutesChanged?: boolean | null; minutesPath?: string }

const { runShepherdCorrectMock, correctCalls, turnResolvers, turnRejecters, cancelMock } = vi.hoisted(() => {
  const correctCalls: Array<{
    projectDir: string
    minutesPath: string
    conversationKey: string
    prompt: string
    resumeSessionId?: string
  }> = []
  const turnResolvers: Array<(r: TurnReply) => void> = []
  const turnRejecters: Array<(e: unknown) => void> = []
  const cancelMock = vi.fn()
  const runShepherdCorrectMock = vi.fn((options: (typeof correctCalls)[number]) => {
    correctCalls.push(options)
    return {
      promise: new Promise<TurnReply>((res, rej) => {
        turnResolvers.push(res)
        turnRejecters.push(rej)
      }),
      cancel: cancelMock,
    }
  })
  return { runShepherdCorrectMock, correctCalls, turnResolvers, turnRejecters, cancelMock }
})
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: runShepherdCorrectMock }))

const PROJECT = "/proj/a"
const MINUTES_REL = "1_Communication/Minutes/20260723_テスト会議.md"
const RENAMED_REL = "1_Communication/Minutes/20260723_1400_テスト会議.md"
const ID = conversationId({ projectDir: PROJECT, chatKey: MINUTES_REL })

afterEach(() => {
  cleanup()
  window.localStorage.removeItem("doggies:shepherd-correct:sessions-v1")
  vi.clearAllMocks()
  correctCalls.length = 0
  turnResolvers.length = 0
  turnRejecters.length = 0
})

/** provider の会話状態を DOM へ書き出す購読側。`mounted` を落として「画面遷移」を模す。 */
function Observer() {
  const { chats } = useMinutesCorrectChat()
  const chat = chats[ID]
  return (
    <div data-testid="chat">
      {chat
        ? `${chat.minutesRelPath}|${chat.thinking}|${chat.updatedVersion}|${chat.sessionId ?? "-"}|${chat.turns
            .map((t) => `${t.prompt}=>${t.reply ?? "-"}:${String(t.changed)}`)
            .join(",")}`
        : "none"}
    </div>
  )
}

/** ターンを要求する操作子（購読側と別コンポーネントにして、購読側だけ畳めるようにする）。 */
function Driver({ prompt, relPath = MINUTES_REL }: { prompt: string; relPath?: string }) {
  const { chats, send, cancel, relocate } = useMinutesCorrectChat()
  const chat = chats[ID]
  return (
    <>
      <button
        onClick={() =>
          send({
            projectDir: PROJECT,
            chatKey: MINUTES_REL,
            minutesRelPath: chat?.minutesRelPath ?? relPath,
            prompt,
            resumeSessionId: chat?.sessionId,
          })
        }
      >
        send
      </button>
      <button onClick={() => cancel({ projectDir: PROJECT, chatKey: MINUTES_REL })}>cancel</button>
      <button onClick={() => relocate({ projectDir: PROJECT, chatKey: MINUTES_REL }, MINUTES_REL, RENAMED_REL)}>relocate</button>
    </>
  )
}

function setup({ observerMounted = true }: { observerMounted?: boolean } = {}) {
  const view = render(
    <MinutesCorrectChatProvider>
      {observerMounted && <Observer />}
      <Driver prompt="参加者を直して" />
    </MinutesCorrectChatProvider>
  )
  const rerenderWith = (mounted: boolean) =>
    view.rerender(
      <MinutesCorrectChatProvider>
        {mounted && <Observer />}
        <Driver prompt="参加者を直して" />
      </MinutesCorrectChatProvider>
    )
  return { ...view, rerenderWith }
}

const send = () => act(() => void screen.getByText("send").click())
const cancel = () => act(() => void screen.getByText("cancel").click())
const state = () => screen.getByTestId("chat").textContent

async function settle(reply: Partial<TurnReply> = {}) {
  await act(async () => {
    turnResolvers[turnResolvers.length - 1]({
      sessionId: "sess-1",
      text: "直しました",
      minutesChanged: true,
      ...reply,
    })
  })
}

describe("走行中ターンの寿命（#1999 AC-1〜AC-5）", () => {
  it("実行中に移動した議事録は、完了応答が元のパスを返しても同じ会話で移動先を修正する", async () => {
    setup()
    send()
    act(() => screen.getByText("relocate").click())
    await settle({ minutesPath: MINUTES_REL })
    send()
    expect(correctCalls[1]).toMatchObject({ minutesPath: RENAMED_REL, conversationKey: MINUTES_REL, resumeSessionId: "sess-1" })
  })
  it("購読側のアンマウントでは犬を止めない（← 戻る / 録音を開く / プロジェクト切替 / 会議開始）", async () => {
    const { rerenderWith } = setup()
    send()
    expect(state()).toContain("|true|")

    // 議事録ビューを畳む（= 上記いずれの操作でも起きるアンマウント）。
    rerenderWith(false)
    expect(cancelMock).not.toHaveBeenCalled()

    // 畳んでいる間にターンが完了する。
    await settle()
    // 戻ってくると会話と結果が復元されている。
    rerenderWith(true)
    expect(state()).toContain("参加者を直して=>直しました:true")
    expect(state()).toContain("|false|1|sess-1|")
  })

  it("停止ボタンだけが犬を止める", () => {
    setup()
    send()
    cancel()
    expect(cancelMock).toHaveBeenCalledTimes(1)
    expect(state()).toContain("|false|")
  })

  it("停止したターンは prompt を残す（打ち切りの痕跡）", () => {
    setup()
    send()
    cancel()
    expect(state()).toContain("参加者を直して=>-:undefined")
  })

  it("停止は本文の読み直しを促す（SIGKILL なので途中まで反映されている可能性がある）", () => {
    setup()
    send()
    const before = state()
    cancel()
    expect(before).toContain("|0|")
    expect(state()).toContain("|1|")
  })

  it("停止後に届いた旧プロセスの応答は新しい状態を壊さない", async () => {
    setup()
    send()
    cancel()
    await settle()
    // 停止で畳んだ turn に、遅れて届いた応答が入り込まない（seq で捨てる）。
    expect(state()).toContain("参加者を直して=>-:undefined")
  })
})

describe("会話の identity とリネーム追随（#1998 / #1463）", () => {
  it("再起動後は現在パスと session ID だけを復元し、同じ会話を再開する", async () => {
    const view = setup()
    send()
    await settle({ minutesPath: RENAMED_REL })
    view.unmount()
    render(<MinutesCorrectChatProvider><Observer /><Driver prompt="続けて" /></MinutesCorrectChatProvider>)
    expect(state()).toBe(`${RENAMED_REL}|false|0|sess-1|`)
    send()
    expect(correctCalls[1]).toMatchObject({
      minutesPath: RENAMED_REL,
      conversationKey: MINUTES_REL,
      resumeSessionId: "sess-1",
    })
  })

  it("会話キーは chatKey（開いた時点の相対パス）で、CLI へ --conversation-key として渡る", () => {
    setup()
    send()
    expect(correctCalls[0]).toMatchObject({
      projectDir: PROJECT,
      minutesPath: MINUTES_REL,
      conversationKey: MINUTES_REL,
      resumeSessionId: undefined,
    })
  })

  it("リネームしたターンの後、会話の的は新パスへ動くが会話キーは動かない", async () => {
    setup()
    send()
    await settle({ minutesPath: RENAMED_REL })
    expect(state()).toContain(`${RENAMED_REL}|false|1|sess-1|`)

    send()
    expect(correctCalls[1]).toMatchObject({
      minutesPath: RENAMED_REL,
      conversationKey: MINUTES_REL,
      resumeSessionId: "sess-1",
    })
  })

  it("2 ターン目は 1 ターン目の session を resume する", async () => {
    setup()
    send()
    await settle()
    send()
    expect(correctCalls[1].resumeSessionId).toBe("sess-1")
  })

  it("走行中の二重送信は無視する", () => {
    setup()
    send()
    send()
    expect(correctCalls).toHaveLength(1)
  })
})

describe("結果の反映", () => {
  it("変更なし（false）のターンは読み直しを促さない", async () => {
    setup()
    send()
    await settle({ minutesChanged: false })
    expect(state()).toContain("|false|0|sess-1|")
  })

  it("判定不能（null）のターンは念のため読み直す", async () => {
    setup()
    send()
    await settle({ minutesChanged: null })
    expect(state()).toContain("|false|1|sess-1|")
  })

  it("失敗したターンはエラー本文を載せ、読み直しを促さない", async () => {
    setup()
    send()
    await act(async () => {
      turnRejecters[0](new Error("boom"))
    })
    expect(state()).toContain("|false|0|")
    expect(state()).toContain("参加者を直して=>エラーが発生しました: boom")
  })
})
