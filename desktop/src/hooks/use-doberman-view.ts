import { useCallback, useRef, useState } from "react"
import type { DobermanKeyContextSize, DobermanOverview, DobermanProposalLedger } from "@/lib/doberman"

/** 整備欄の目次と整理ルール（`doberman overview` の応答のうち、ほかに持ち主の無いもの）。 */
export type DobermanOverviewView = Pick<DobermanOverview, "indexes" | "targets">

/**
 * Doberman の整備欄が出す値（目次・整理ルール・基本文脈の字数・返事待ち）を案件ごとに 1 つずつ持ち、どの応答を採るかを
 * 決める（#237）。処理の起動は DobermanChatProvider が持ち、ここへは始まり・終わりと利用者の操作を知らせるだけにする。
 *
 * 案件ごとの番号は、整備欄の読み取りを始めたときと、更新案の公開・解決を画面が知ったときに進める。古い応答の扱いは
 * 応答の種類で違う。
 * - 整備欄の読み取り: 古い応答は全体を捨てる。最新でも返事待ちが `null`（台帳が無い）なら、今の返事待ちを保つ。
 * - 開いたときの判定: 古い応答からは台帳と字数を採らない（判定の状態と整理の会話の開始は呼び出し元が続ける）。
 */
export function useDobermanView() {
  const gens = useRef<Record<string, number>>({})
  const [overviews, setOverviews] = useState<Record<string, DobermanOverviewView>>({})
  const [keyContexts, setKeyContexts] = useState<Partial<Record<string, DobermanKeyContextSize>>>({})
  const [ledgers, setLedgers] = useState<Record<string, DobermanProposalLedger>>({})
  const advance = useCallback((dir: string) => (gens.current[dir] = (gens.current[dir] ?? 0) + 1), [])
  const latest = useCallback((dir: string) => gens.current[dir], [])
  const putKeyContext = useCallback((dir: string, size: DobermanKeyContextSize | undefined) => {
    if (size) setKeyContexts(prev => ({ ...prev, [dir]: size }))
  }, [])

  /** 整備欄の読み取りを始めた。返す番号を終わりの知らせに添える。 */
  const readStarted = advance
  /** 整備欄の読み取りが終わった。この番号がまだ最新なら採って true を返す。 */
  const readFinished = useCallback((dir: string, gen: number, overview: DobermanOverview) => {
    if (gens.current[dir] !== gen) return false
    setOverviews(prev => ({ ...prev, [dir]: { indexes: overview.indexes, targets: overview.targets } }))
    putKeyContext(dir, overview.key_context)
    const { waiting } = overview
    // 確認の失敗は開いたときの判定の答えのまま保つ（読み取りは返さない）。
    if (waiting) setLedgers(prev => ({ ...prev, [dir]: { waiting, checkFailed: prev[dir]?.checkFailed ?? false } }))
    return true
  }, [putKeyContext])
  /** 開いたときの判定を始めた。番号は進めず、今の番号を終わりの知らせに添える。 */
  const checkStarted = latest
  /** 開いたときの判定が終わった。始めてから番号が進んでいなければ台帳と字数を採って true を返す。 */
  const checkFinished = useCallback((dir: string, gen: number | undefined, ledger: DobermanProposalLedger, keyContext: DobermanKeyContextSize | undefined) => {
    if (gens.current[dir] !== gen) return false
    setLedgers(prev => ({ ...prev, [dir]: ledger }))
    putKeyContext(dir, keyContext)
    return true
  }, [putKeyContext])
  /** 更新案を公開したと画面が知った。読み直しを待たずに返事待ちへ載せる。 */
  const proposalPublished = useCallback((dir: string, chatKey: string, revision?: string) => {
    advance(dir)
    setLedgers(prev => {
      const waiting = (prev[dir]?.waiting ?? []).filter(row => row.kind !== "proposal")
      return { ...prev, [dir]: { waiting: [...waiting, { kind: "proposal", chat_key: chatKey, consent: "apply", revision }], checkFailed: false } }
    })
  }, [advance])
  /** 更新案が返事で終わった（反映・見送り）と画面が知った。読み直しを待たずに返事待ちから外す。 */
  const proposalResolved = useCallback((dir: string) => {
    advance(dir)
    setLedgers(prev => {
      const ledger = prev[dir]
      if (!ledger) return prev
      return { ...prev, [dir]: { ...ledger, waiting: ledger.waiting.filter(row => row.kind !== "proposal") } }
    })
  }, [advance])

  return { overviews, keyContexts, ledgers, latest, readStarted, readFinished, checkStarted, checkFinished, proposalPublished, proposalResolved }
}
