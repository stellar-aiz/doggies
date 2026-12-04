// 自由入力欄の見せ方（#1925）を、実 DOM を起こさずに表として回す。
//
// silent ランチャー / 即時実行型 × 正常終了 / 確認質問 / 失敗 / 停止 の 8 パターンは、
// 起点と終わり方の違いを出来事の並びに写すと同じ 1 本の線になる。パネルの描画テスト
// （ai-agent-panel.test.tsx）は「画面と操作」を見る側で、ここは判定そのものを見る側。
import { describe, expect, it } from "vitest"
import { composerMode, isPreparingLaunch } from "@/components/ai-agent/composer-policy"
import { reduceLaunch, type Launch, type LaunchEvent } from "@/components/ai-agent/launch-state"

type Chat = { title: string; turns: string[]; launch?: Launch }

const newChat = (): Chat => ({ title: "新しいチャット", turns: [] })

/** 出来事を順に適用し、各段階の見せ方を並べる。 */
function trace(events: LaunchEvent[]): string[] {
  let chat = newChat()
  const modes = [composerMode(chat)]
  for (const event of events) {
    chat = reduceLaunch(chat, event)
    modes.push(composerMode(chat))
  }
  return modes
}

// 起点の 2 種は、どちらも launch → run の同じ並びになる。silent は 2 つの出来事の間に
// ユーザーのランチャー入力が挟まる（＝ hidden の局面が画面に出る）だけで、即時実行型は
// 同じ操作で 2 つを続けて出す。**記録の書き方が入口ごとに分かれない**のがこの形の要点。
const ENTRY: LaunchEvent[] = [{ kind: "launch", draft: "" }, { kind: "run" }]
const ENTRIES = { silent: ENTRY, immediate: ENTRY }
// 終わり方の 4 種。応答終了・確認質問・失敗は同じ「1 応答の区切り」で、停止だけ経路が違う。
const ENDINGS: Record<string, LaunchEvent> = {
  reply: { kind: "settle" },
  question: { kind: "settle" },
  failure: { kind: "settle" },
  stop: { kind: "abort" },
}

describe("自由入力欄の見せ方（#1925）", () => {
  it("プリセット由来でない会話は常にチャット入力", () => {
    expect(composerMode(undefined)).toBe("chat")
    expect(composerMode(newChat())).toBe("chat")
    // 自由入力からの送信は局面を作らないので、実行中でもチャット入力のまま
    // （送信ボタンが停止ボタンへ替わるのは入力欄の中の話）。
    expect(composerMode(reduceLaunch(newChat(), { kind: "run" }))).toBe("chat")
  })

  it("silent ランチャー: 選択で畳み、実行中は停止だけ、応答終了で戻る", () => {
    expect(trace([...ENTRIES.silent, ENDINGS.reply])).toEqual(["chat", "hidden", "stop-only", "chat"])
  })

  it("即時実行型: 入力画面を挟まず実行中へ進み、以降は同じ", () => {
    expect(trace([...ENTRIES.immediate, ENDINGS.reply])).toEqual(["chat", "hidden", "stop-only", "chat"])
  })

  for (const [entry, events] of Object.entries(ENTRIES)) {
    for (const [ending, last] of Object.entries(ENDINGS)) {
      it(`${entry}: ${ending} で自由入力欄が戻る`, () => {
        expect(trace([...events, last]).at(-1)).toBe("chat")
      })
    }
  }

  it("実行前に戻ると、実行を始めずに自由入力欄が戻る", () => {
    expect(trace([{ kind: "launch", draft: "" }, { kind: "back" }])).toEqual(["chat", "hidden", "chat"])
  })
})

describe("実行前の局面（#1925）", () => {
  it("戻る・カードへのフォーカスは実行前だけ", () => {
    const opened = reduceLaunch(newChat(), { kind: "launch", draft: "" })
    expect(isPreparingLaunch(opened)).toBe(true)
    // 実行が始まったら取りやめではなく「生成を停止」に切り替わる。
    expect(isPreparingLaunch(reduceLaunch(opened, { kind: "run" }))).toBe(false)
    // 応答終了で自由入力欄が戻るときに、カードへフォーカスを移し直さない。
    expect(isPreparingLaunch(reduceLaunch(opened, { kind: "settle" }))).toBe(false)
    expect(isPreparingLaunch(newChat())).toBe(false)
    expect(isPreparingLaunch(undefined)).toBe(false)
  })
})
