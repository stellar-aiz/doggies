// @vitest-environment jsdom
// 整備欄の表示値と応答の採否（#237）。読み取りと開いたときの判定で、古い応答の扱いが違うことを確かめる。
import { describe, expect, it } from "vitest"
import { act, renderHook } from "@testing-library/react"
import type { DobermanKeyContextSize, DobermanContextStatus, DobermanProposalLedger } from "@/lib/doberman"
import { situationOf, useDobermanView } from "./use-doberman-view"

const DIR = "/project"
const size = (total: number): DobermanKeyContextSize => ({ files: { "charter.md": total }, total, limit: 5000, over: false, unreadable: [] })
const contextStatusOf = (over: Partial<DobermanContextStatus> = {}): DobermanContextStatus => ({
  key_context: size(100), waiting: [], ...over,
})
const TIDY: DobermanProposalLedger["waiting"][number] = { kind: "tidy", chat_key: "sk1-tidy", consent: "reply" }

describe("useDobermanView", () => {
  it("読み取りの応答は字数・返事待ちをそれぞれ 1 か所に置き、応答そのものは持たない", () => {
    const { result } = renderHook(() => useDobermanView())
    act(() => { result.current.readFinished(DIR, result.current.readStarted(DIR), contextStatusOf({ waiting: [TIDY] })) })
    expect(result.current.keyContexts[DIR]?.total).toBe(100)
    expect(result.current.ledgers[DIR]).toEqual({ waiting: [TIDY] })
  })

  it("古い読み取りは応答全体を捨て、最新でも返事待ちが null なら今の返事待ちと確認の失敗を保つ", () => {
    const { result } = renderHook(() => useDobermanView())
    act(() => { result.current.checkFinished(DIR, result.current.checkStarted(DIR), { waiting: [TIDY] }, size(50)) })
    let old = 0
    act(() => { old = result.current.readStarted(DIR) })
    const latest = result.current.readStarted(DIR)
    let adopted = true
    act(() => { adopted = result.current.readFinished(DIR, old, contextStatusOf({ key_context: size(999), waiting: [] })) })
    expect(adopted).toBe(false)
    expect(result.current.keyContexts[DIR]?.total).toBe(50)
    act(() => { adopted = result.current.readFinished(DIR, latest, contextStatusOf({ waiting: null })) })
    expect(adopted).toBe(true)
    expect(result.current.ledgers[DIR]).toEqual({ waiting: [TIDY] })
    expect(result.current.keyContexts[DIR]?.total).toBe(100)
  })

  it("判定の間に整備欄を読み直していたら、判定の台帳と字数を採らない", () => {
    const { result } = renderHook(() => useDobermanView())
    const started = result.current.checkStarted(DIR)
    act(() => { result.current.readStarted(DIR) })
    let adopted = true
    act(() => { adopted = result.current.checkFinished(DIR, started, { waiting: [TIDY] }, size(70)) })
    expect(adopted).toBe(false)
    expect(result.current.ledgers[DIR]).toBeUndefined()
    expect(result.current.keyContexts[DIR]).toBeUndefined()
  })

  it("判定は番号を進めないので、判定の後に始めた読み取りは採る", () => {
    const { result } = renderHook(() => useDobermanView())
    const gen = result.current.readStarted(DIR)
    act(() => { result.current.checkFinished(DIR, result.current.checkStarted(DIR), { waiting: [] }, size(10)) })
    let adopted = false
    act(() => { adopted = result.current.readFinished(DIR, gen, contextStatusOf()) })
    expect(adopted).toBe(true)
  })
})

// 整備欄が読む判断（#260）。返事を待つのは整理の提案だけ（Issue #312）。
describe("situationOf", () => {
  const of = (tidy?: Parameters<typeof situationOf>[0]["tidyStatus"][string]) => situationOf({ tidyStatus: tidy ? { [DIR]: tidy } : {} }, DIR)

  it("返事待ちに並ぶのは出し終えた整理の提案だけで、作成の途中と作れなかった理由は案内に出す", () => {
    expect(of()).toEqual({ requests: [], tidyNotes: [] })
    expect(of({ status: "proposed", chatKey: "sk1-t", consent: "reply" })).toEqual({
      requests: [{ kind: "tidy", chatKey: "sk1-t", consent: "reply" }], tidyNotes: [],
    })
    expect(of({ status: "checking" }).tidyNotes).toEqual(["tidying"])
    expect(of({ status: "failed" }).tidyNotes).toEqual(["tidy_failed"])
    expect(of({ status: "stopped" }).tidyNotes).toEqual(["tidy_stopped"])
  })
})
