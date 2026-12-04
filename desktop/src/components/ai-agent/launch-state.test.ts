// プリセット由来のターンの遷移表（#1925）を、局面 × 出来事の全マスで固定する。
//
// ここが守るのは 1 点に尽きる: **自由入力欄が二度と戻らない会話を作らない**。
// 終了経路（settle / abort / back）はどの局面から来ても必ず launch を落とす、という
// 不変則を全マスの網羅で押さえるので、局面を足す人・イベントを足す人は表を埋めるまで
// ここで落ちる。
import { describe, expect, it } from "vitest"
import { reduceLaunch, type Launch, type LaunchEvent } from "@/components/ai-agent/launch-state"

type Chat = { title: string; turns: string[]; launch?: Launch }

const UNDO = { draft: "選択前の下書き", title: "新しいチャット" }

const idle = (): Chat => ({ title: "新しいチャット", turns: [] })
const composing = (): Chat => ({ title: "データの棚卸し", turns: ["t1"], launch: { phase: "composing", undo: UNDO } })
const running = (): Chat => ({ title: "データの棚卸し", turns: ["t1"], launch: { phase: "running", undo: UNDO } })

const SITUATIONS = { idle, composing, running }
// 出来事の全種。ここに 1 つ足すと、下の網羅テストが全局面ぶんの期待値を要求する。
const EVENTS: LaunchEvent[] = [
  { kind: "launch", draft: "選択前の下書き" },
  { kind: "run" },
  { kind: "settle" },
  { kind: "abort" },
  { kind: "back" },
]

// 期待する遷移表（実装の NEXT とは独立に、ここへ手で書く）。
const EXPECTED: Record<keyof typeof SITUATIONS, Record<LaunchEvent["kind"], Launch["phase"] | "idle">> = {
  idle: { launch: "composing", run: "idle", settle: "idle", abort: "idle", back: "idle" },
  composing: { launch: "composing", run: "running", settle: "idle", abort: "idle", back: "idle" },
  running: { launch: "composing", run: "running", settle: "idle", abort: "idle", back: "idle" },
}

describe("プリセット局面の遷移表（#1925）", () => {
  for (const [name, make] of Object.entries(SITUATIONS)) {
    for (const event of EVENTS) {
      it(`${name} + ${event.kind} → ${EXPECTED[name as keyof typeof SITUATIONS][event.kind]}`, () => {
        const next = reduceLaunch(make(), event)
        expect(next.launch?.phase ?? "idle").toBe(EXPECTED[name as keyof typeof SITUATIONS][event.kind])
      })
    }
  }

  it("終了経路（settle / abort / back）はどの局面からでも自由入力欄を戻す", () => {
    for (const make of Object.values(SITUATIONS)) {
      for (const kind of ["settle", "abort", "back"] as const) {
        expect(reduceLaunch(make(), { kind }).launch, kind).toBeUndefined()
      }
    }
  })

  it("入力欄を戻す局面はイベントの種類だけで決まる（表の網羅）", () => {
    // 表の全マスを走査し、"idle" になる列 = 自由入力欄が戻る経路の一覧を固定する。
    const reopening = EVENTS.filter((e) =>
      Object.values(SITUATIONS).every((make) => reduceLaunch(make(), e).launch === undefined)
    ).map((e) => e.kind)
    expect(reopening.sort()).toEqual(["abort", "back", "settle"])
  })
})

describe("戻る用スナップショット（#1925）", () => {
  it("launch は選択直前の下書きとタイトルを控える", () => {
    const next = reduceLaunch(idle(), { kind: "launch", draft: "書きかけ" })
    expect(next.launch?.undo).toEqual({ draft: "書きかけ", title: "新しいチャット" })
  })

  it("実行へ進んでもスナップショットは取り直さない（ランチャー間の内部遷移でも同じ）", () => {
    const opened = reduceLaunch(idle(), { kind: "launch", draft: "書きかけ" })
    const renamed = { ...opened, title: "ルーチン業務の実行" }
    expect(reduceLaunch(renamed, { kind: "run" }).launch?.undo).toEqual(opened.launch?.undo)
  })

  it("戻るはプリセット選択そのものを取り消す（タイトルとターンを選択前へ戻す）", () => {
    const next = reduceLaunch(composing(), { kind: "back" })
    expect(next).toEqual({ title: UNDO.title, turns: [], launch: undefined })
  })

  it("プリセット由来でない会話の戻る／停止はタイトルもターンも触らない", () => {
    const chat = { title: "自由入力のチャット", turns: ["t1"] }
    expect(reduceLaunch(chat, { kind: "back" })).toEqual({ ...chat, launch: undefined })
    expect(reduceLaunch(chat, { kind: "abort" })).toEqual({ ...chat, launch: undefined })
  })

  it("会話の他のフィールドは素通しする", () => {
    const chat = { title: "t", turns: [], thinking: true, claudeSessionId: "abc" }
    expect(reduceLaunch(chat, { kind: "settle" })).toMatchObject({ thinking: true, claudeSessionId: "abc" })
  })
})
