// @vitest-environment jsdom
// 整備欄の表示値と応答の採否（#237）。読み取りと開いたときの判定で、古い応答の扱いが違うことを確かめる。
import { describe, expect, it } from "vitest"
import { act, renderHook } from "@testing-library/react"
import type { DobermanKeyContextSize, DobermanOverview, DobermanProposalLedger } from "@/lib/doberman"
import { useDobermanView } from "./use-doberman-view"

const DIR = "/project"
const size = (total: number): DobermanKeyContextSize => ({ files: { "charter.md": total }, total, limit: 5000, over: false, unreadable: [] })
const overviewOf = (over: Partial<DobermanOverview> = {}): DobermanOverview => ({
  indexes: [{ target: "work", pages: [".doggies/index/work/ALL_INDEX.md"] }], targets: { work: { folder: true } },
  key_context: size(100), waiting: [], ...over,
})
const TIDY: DobermanProposalLedger["waiting"][number] = { kind: "tidy", chat_key: "sk1-tidy", consent: "reply" }

describe("useDobermanView", () => {
  it("読み取りの応答は目次・整理ルール・字数・返事待ちをそれぞれ 1 か所に置き、応答そのものは持たない", () => {
    const { result } = renderHook(() => useDobermanView())
    act(() => { result.current.readFinished(DIR, result.current.readStarted(DIR), overviewOf({ waiting: [TIDY] })) })
    expect(result.current.overviews[DIR]).toEqual({ indexes: overviewOf().indexes, targets: overviewOf().targets })
    expect(result.current.keyContexts[DIR]?.total).toBe(100)
    expect(result.current.ledgers[DIR]).toEqual({ waiting: [TIDY], checkFailed: false })
  })

  it("古い読み取りは応答全体を捨て、最新でも返事待ちが null なら今の返事待ちと確認の失敗を保つ", () => {
    const { result } = renderHook(() => useDobermanView())
    act(() => { result.current.checkFinished(DIR, result.current.checkStarted(DIR), { waiting: [TIDY], checkFailed: true }, size(50)) })
    let old = 0
    act(() => { old = result.current.readStarted(DIR) })
    const latest = result.current.readStarted(DIR)
    let adopted = true
    act(() => { adopted = result.current.readFinished(DIR, old, overviewOf({ key_context: size(999), waiting: [] })) })
    expect(adopted).toBe(false)
    expect(result.current.keyContexts[DIR]?.total).toBe(50)
    expect(result.current.overviews[DIR]).toBeUndefined()
    act(() => { adopted = result.current.readFinished(DIR, latest, overviewOf({ waiting: null })) })
    expect(adopted).toBe(true)
    expect(result.current.ledgers[DIR]).toEqual({ waiting: [TIDY], checkFailed: true })
    expect(result.current.keyContexts[DIR]?.total).toBe(100)
  })

  it("判定の間に更新案が公開・解決されたら、判定の台帳と字数を採らない", () => {
    const { result } = renderHook(() => useDobermanView())
    const started = result.current.checkStarted(DIR)
    act(() => { result.current.proposalPublished(DIR, "sk1-proposal", "r1") })
    act(() => { result.current.proposalResolved(DIR) })
    let adopted = true
    act(() => { adopted = result.current.checkFinished(DIR, started, { waiting: [{ kind: "proposal", chat_key: "sk1-proposal", consent: "apply" }], checkFailed: false }, size(70)) })
    expect(adopted).toBe(false)
    expect(result.current.ledgers[DIR]?.waiting).toEqual([])
    expect(result.current.keyContexts[DIR]).toBeUndefined()
  })

  it("判定は番号を進めないので、判定の後に始めた読み取りは採る", () => {
    const { result } = renderHook(() => useDobermanView())
    const gen = result.current.readStarted(DIR)
    act(() => { result.current.checkFinished(DIR, result.current.checkStarted(DIR), { waiting: [], checkFailed: false }, size(10)) })
    let adopted = false
    act(() => { adopted = result.current.readFinished(DIR, gen, overviewOf()) })
    expect(adopted).toBe(true)
  })
})
