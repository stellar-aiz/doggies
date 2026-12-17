// @vitest-environment jsdom
// 整備欄の表示値と応答の採否（#237）。読み取りと開いたときの判定で、古い応答の扱いが違うことを確かめる。
import { describe, expect, it } from "vitest"
import { act, renderHook } from "@testing-library/react"
import type { DobermanKeyContextSize, DobermanOverview, DobermanProposalLedger } from "@/lib/doberman"
import type { DobermanJob, DobermanTurn } from "@/lib/doberman-jobs"
import { situationOf, useDobermanView } from "./use-doberman-view"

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
    expect(result.current.ledgers[DIR]).toEqual({ waiting: [TIDY] })
  })

  it("古い読み取りは応答全体を捨て、最新でも返事待ちが null なら今の返事待ちと確認の失敗を保つ", () => {
    const { result } = renderHook(() => useDobermanView())
    act(() => { result.current.checkFinished(DIR, result.current.checkStarted(DIR), { waiting: [TIDY] }, size(50)) })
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
    expect(result.current.ledgers[DIR]).toEqual({ waiting: [TIDY] })
    expect(result.current.keyContexts[DIR]?.total).toBe(100)
  })

  it("判定の間に更新案が公開・解決されたら、判定の台帳と字数を採らない", () => {
    const { result } = renderHook(() => useDobermanView())
    const started = result.current.checkStarted(DIR)
    act(() => { result.current.proposalPublished(DIR, "sk1-proposal", "r1") })
    act(() => { result.current.proposalResolved(DIR) })
    let adopted = true
    act(() => { adopted = result.current.checkFinished(DIR, started, { waiting: [{ kind: "proposal", chat_key: "sk1-proposal", consent: "apply" }] }, size(70)) })
    expect(adopted).toBe(false)
    expect(result.current.ledgers[DIR]?.waiting).toEqual([])
    expect(result.current.keyContexts[DIR]).toBeUndefined()
  })

  it("判定は番号を進めないので、判定の後に始めた読み取りは採る", () => {
    const { result } = renderHook(() => useDobermanView())
    const gen = result.current.readStarted(DIR)
    act(() => { result.current.checkFinished(DIR, result.current.checkStarted(DIR), { waiting: [] }, size(10)) })
    let adopted = false
    act(() => { adopted = result.current.readFinished(DIR, gen, overviewOf()) })
    expect(adopted).toBe(true)
  })
})

// 整備欄と提案チャットが共有する判断（#260）。画面を介さず、優先順位と送信の制限の範囲だけを確かめる。
describe("situationOf", () => {
  type Facts = Parameters<typeof situationOf>[0]
  const facts = (over: Partial<Facts> = {}): Facts => ({
    jobs: {}, pending: {}, generating: {}, dismissing: {}, tidyStatus: {}, autoPatrols: {}, overviews: {},
    proposalStatus: { [DIR]: { status: "no_proposal" } },
    lastPatrols: { [DIR]: { run: { run_id: "r", outcome: "done", targets: { work: { state: "done" } } } } }, ...over,
  })
  const headline = (over?: Partial<Facts>) => situationOf(facts(over), DIR).headline
  const pending = { [DIR]: { status: "reply_pending", chatKey: "sk1-p", consent: "apply" } } as const
  const revised = [{ result: { proposal_revision: "tk1-old" } }] as DobermanTurn[]
  const running = (chatKey: string, projectDir = DIR) =>
    ({ [chatKey]: { projectDir, chatKey, turns: [{ status: "streaming" }] } as unknown as DobermanJob })

  it("整備済みは、成功の記録と案が無いことの両方が分かるときだけ", () => {
    expect(headline()).toBe("maintained")
    expect(headline({ proposalStatus: {} })).toBeUndefined()
    expect(headline({ proposalStatus: {}, overviews: { [DIR]: { indexes: [], targets: {} } } })).toBe("maintained")
    for (const status of ["checking", "failed", "stopped", "not_started"] as const) expect(headline({ proposalStatus: { [DIR]: { status } } })).toBeUndefined()
    for (const status of ["checking", "failed", "stopped"] as const) expect(headline({ tidyStatus: { [DIR]: { status } } })).toBeUndefined()
    expect(headline({ lastPatrols: { [DIR]: { external: true, run: { run_id: "r", outcome: "done", targets: { work: { state: "done" } } } } } })).toBeUndefined()
    expect(headline({ lastPatrols: { [DIR]: { run: { run_id: "r", outcome: "done", targets: {} } } } })).toBeUndefined()
    expect(headline({ proposalStatus: pending })).toBe("awaiting")
    expect(headline({ proposalStatus: pending, autoPatrols: { [DIR]: { status: "running", startedAt: 1 } } })).toBe("maintaining")
  })

  it("「提案を確認する」を押せないのは、到達時の問い合わせ中・判定中・作成中・返事待ちの案があるときだけ（Issue #315）", () => {
    const can = (over?: Partial<Facts>) => situationOf(facts(over), DIR).canCheckProposals
    expect(can()).toBe(true)
    expect(can({ proposalStatus: {} })).toBe(true) // 判定したことが無くても押せる（自動整備を止めていても起こせる）
    for (const status of ["failed", "stopped", "not_started", "baseline"] as const) expect(can({ proposalStatus: { [DIR]: { status } } })).toBe(true)
    for (const status of ["failed", "stopped"] as const) expect(can({ tidyStatus: { [DIR]: { status } } })).toBe(true)
    // 資料の整備中かは見ない
    expect(can({ autoPatrols: { [DIR]: { status: "running", startedAt: 1, manual: true } } })).toBe(true)
    expect(can({ proposalStatus: { [DIR]: { status: "checking" } } })).toBe(false)
    expect(can({ tidyStatus: { [DIR]: { status: "checking" } } })).toBe(false)
    expect(can({ proposalStatus: pending })).toBe(false)
    expect(can({ tidyStatus: { [DIR]: { status: "proposed", chatKey: "sk1-t", consent: "reply" } } })).toBe(false)
    expect(can({ lastPatrols: { [DIR]: { checking: true } } })).toBe(false)
  })

  it("送信を止めるのは、ほかの処理が提案のロックを使う間の提案の会話だけ", () => {
    const generating = situationOf(facts({ generating: { [DIR]: { proposal: "sk1-new" } } }), DIR)
    expect(generating.replyBlock("sk1-old", revised)).toBe("working")
    expect(generating.replyBlock("sk1-chat", [])).toBeUndefined()
    const replying = situationOf(facts({ proposalStatus: pending, jobs: running("sk1-p") }), DIR)
    expect(replying.dismissBlock).toBe("working")
    expect(replying.replyBlock("sk1-p", [])).toBeUndefined() // 自分の返信の処理は、入力欄の実行中が示す
    expect(replying.replyBlock("sk1-old", revised)).toBe("working")
    expect(situationOf(facts({ proposalStatus: pending, dismissing: { [DIR]: true } }), DIR).replyBlock("sk1-p", [])).toBe("dismissing")
    // 通常の会話・別の案件の返信・整理案の作成・整備の本体は、提案のロックを使わない
    for (const over of [{ jobs: running("sk1-chat") }, { jobs: running("sk1-p", "/other") }, { generating: { [DIR]: { tidy: "sk1-t" } } },
      { autoPatrols: { [DIR]: { status: "running" as const, startedAt: 1 } } }]) {
      expect(situationOf(facts({ proposalStatus: pending, ...over }), DIR).dismissBlock).toBeUndefined()
    }
  })
})
