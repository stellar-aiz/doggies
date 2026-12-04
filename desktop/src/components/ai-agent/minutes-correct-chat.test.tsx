// @vitest-environment jsdom
// 議事録メンテチャットの回帰テスト（#1382 / #1999）。
//
// #1999 で会話状態と実行の寿命が MinutesCorrectChatProvider へ移ったので、本テストは
// 「provider の状態がどう描かれるか」と「操作が provider へどう要求として出るか」を見る。
// 実行そのもの（spawn / kill / リネーム追随）は minutes-correct-chat-provider.test.tsx が持つ。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"

// react-markdown の描画は本テストの関心外。素の div に落とす。
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

import { MinutesCorrectChat } from "@/components/ai-agent/minutes-correct-chat"
import {
  MinutesCorrectChatContext,
  conversationId,
  type MinutesCorrectChat as Chat,
  type MinutesCorrectChatContextType,
} from "@/hooks/useMinutesCorrectChat"

const PROJECT = "/proj/a"
const MINUTES_REL = "1_Communication/Minutes/20260723_テスト会議.md"
const ID = conversationId({ projectDir: PROJECT, chatKey: MINUTES_REL })

// jsdom は scrollIntoView 未実装。末尾追従（useChatSurface、#1416）が呼ぶので no-op に差し替える。
window.HTMLElement.prototype.scrollIntoView = vi.fn()

afterEach(cleanup)

function renderChat(chat?: Partial<Chat>) {
  const send = vi.fn()
  const cancel = vi.fn()
  const value: MinutesCorrectChatContextType = {
    chats: chat
      ? { [ID]: { minutesRelPath: MINUTES_REL, turns: [], thinking: false, updatedVersion: 0, ...chat } }
      : {},
    send,
    cancel,
    relocate: vi.fn(),
  }
  render(
    <MinutesCorrectChatContext.Provider value={value}>
      <MinutesCorrectChat projectDir={PROJECT} minutesRelPath={MINUTES_REL} chatKey={MINUTES_REL} />
    </MinutesCorrectChatContext.Provider>
  )
  return { send, cancel }
}

const composer = () => screen.getByPlaceholderText<HTMLTextAreaElement>("シェパードに議事録の修正を依頼… (Enter で送信)")

function type(text: string) {
  fireEvent.change(composer(), { target: { value: text } })
}

describe("書き込み結果の表示（#1382）", () => {
  it("書き換わったターンは「更新しました」を出す", () => {
    renderChat({ turns: [{ id: "t1", prompt: "参加者を直して", reply: "直しました", changed: true }] })
    expect(screen.getByText("議事録を更新しました")).toBeTruthy()
  })

  it("応答が「更新しました」でも書き換わっていなければ未反映と表示する", () => {
    renderChat({ turns: [{ id: "t1", prompt: "ファイル名を直して", reply: "更新しました", changed: false }] })
    expect(screen.getByText("ファイルの変更はありません（未反映）")).toBeTruthy()
    expect(screen.queryByText("議事録を更新しました")).toBeNull()
  })

  it("判定不能（null）は成功とも失敗とも言わない", () => {
    renderChat({ turns: [{ id: "t1", prompt: "直して", reply: "直しました", changed: null }] })
    expect(screen.getByText("更新の有無を確認できませんでした")).toBeTruthy()
  })

  it("エラーのターンには書き込み結果を出さない（changed が付かない）", () => {
    renderChat({ turns: [{ id: "t1", prompt: "直して", reply: "失敗しました", isError: true }] })
    expect(screen.queryByText("ファイルの変更はありません（未反映）")).toBeNull()
    expect(screen.queryByText("更新の有無を確認できませんでした")).toBeNull()
  })
})

describe("送信・停止は provider への要求だけ（#1999）", () => {
  it("送信は会話の現在パスと resume session を添えて send する", () => {
    const { send } = renderChat({ minutesRelPath: "1_Communication/Minutes/20260723_1400_改名後.md", sessionId: "sess-1" })
    type("参加者を直して")
    fireEvent.click(screen.getByLabelText("送信"))
    expect(send).toHaveBeenCalledWith({
      projectDir: PROJECT,
      chatKey: MINUTES_REL,
      // 親の選択（MINUTES_REL）ではなく、会話が持つ現在パス（リネーム追随済み）を送る。
      minutesRelPath: "1_Communication/Minutes/20260723_1400_改名後.md",
      prompt: "参加者を直して",
      resumeSessionId: "sess-1",
    })
  })

  it("会話が無い初回は親の選択を種に send する", () => {
    const { send } = renderChat()
    type("直して")
    fireEvent.click(screen.getByLabelText("送信"))
    expect(send).toHaveBeenCalledWith({
      projectDir: PROJECT,
      chatKey: MINUTES_REL,
      minutesRelPath: MINUTES_REL,
      prompt: "直して",
      resumeSessionId: undefined,
    })
  })

  it("走行中は停止ボタンが出て、押すと cancel を要求する", () => {
    const { cancel } = renderChat({ thinking: true, turns: [{ id: "t1", prompt: "直して" }] })
    fireEvent.click(screen.getByLabelText("生成を停止"))
    expect(cancel).toHaveBeenCalledWith({ projectDir: PROJECT, chatKey: MINUTES_REL })
  })

  it("走行中は送信ボタンを出さない（二重起動させない）", () => {
    renderChat({ thinking: true, turns: [{ id: "t1", prompt: "直して" }] })
    expect(screen.queryByLabelText("送信")).toBeNull()
  })
})

describe("停止したターンの表示（#1999）", () => {
  it("応答未着のまま走行が畳まれたターンは「停止しました」を出し、未反映と断定しない", () => {
    renderChat({ thinking: false, turns: [{ id: "t1", prompt: "ネクストラではなくNextraです" }] })
    expect(screen.getByText("停止しました（途中まで反映された可能性があります）")).toBeTruthy()
    // 「議事録を切り替えたため中断されました（未反映）」はもう出ない（寿命が provider へ移った）。
    expect(screen.queryByText(/議事録を切り替えたため/)).toBeNull()
    expect(screen.queryByText(/未反映）。/)).toBeNull()
  })

  it("走行中のターンには停止表示を出さない", () => {
    renderChat({ thinking: true, turns: [{ id: "t1", prompt: "直して" }] })
    expect(screen.queryByText(/停止しました/)).toBeNull()
  })
})

describe("会話の復元（#1999）", () => {
  it("マウント時に provider の会話履歴をそのまま描く（議事録を閉じても失われない）", () => {
    renderChat({
      turns: [
        { id: "t1", prompt: "1 ターン目", reply: "直しました", changed: true },
        { id: "t2", prompt: "2 ターン目", reply: "直しました", changed: true },
      ],
    })
    expect(screen.getByText("1 ターン目")).toBeTruthy()
    expect(screen.getByText("2 ターン目")).toBeTruthy()
  })
})

describe("会話が無い状態の描画（無限ループの回帰）", () => {
  it("会話が 1 件も無くても描画が落ち着く（毎 render で新しい turns 配列を作らない）", () => {
    // 実装中に踏んだ無限ループの pin。`chat?.turns ?? []` と書くと識別子が毎 render で
    // 変わり、末尾追従の effect（useChatSurface の beginTurn = setState）が依存の変化で
    // 再発火し続けて「effect → setState → render → 新しい []」が止まらなくなる。
    // その状態ではこのテストが返らない（CPU 100% で回り続ける）。
    renderChat()
    expect(composer()).toBeTruthy()
    // 会話が無いので履歴領域そのものが出ない（送信欄だけ）。
    expect(screen.queryByLabelText("生成を停止")).toBeNull()
  })
})
