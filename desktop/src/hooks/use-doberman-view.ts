import { useCallback, useRef, useState } from "react"
import type { DobermanKeyContextSize, DobermanContextStatus, DobermanProposalLedger } from "@/lib/doberman"
import { pendingRequests, useDobermanChat, type DobermanChatContextType, type DobermanPendingRequest } from "@/hooks/useDobermanChat"

/**
 * 案件ごとの番号は、整備欄の読み取りを始めたときに進める。古い応答の扱いは応答の種類で違う。
 * - 整備欄の読み取り: 古い応答は全体を捨てる。最新でも返事待ちが `null`（台帳が無い）なら、今の返事待ちを保つ。
 * - 開いたときの判定: 古い応答からは台帳と字数を採らない（判定の状態と整理の会話の開始は呼び出し元が続ける）。
 */
export function useDobermanView() {
  const gens = useRef<Record<string, number>>({})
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
  const readFinished = useCallback((dir: string, gen: number, status: DobermanContextStatus) => {
    if (gens.current[dir] !== gen) return false
    putKeyContext(dir, status.key_context)
    const { waiting } = status
    if (waiting) setLedgers(prev => ({ ...prev, [dir]: { waiting } }))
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

  return { keyContexts, ledgers, latest, readStarted, readFinished, checkStarted, checkFinished }
}

/** 整理案の作成の案内。返事待ちの案は requests が示すので含めない。 */
export type DobermanTidyNote = "tidying" | "tidy_failed" | "tidy_stopped"

/**
 * 案件の今の状況（#260）。整備欄はこれを読み、画面では判断し直さない。保存する状態ではなく、台帳と会話の job から毎回
 * 導出する。議事録で確定した事実は自動整備が反映するので、返事を待つのは整理の提案だけ（Issue #312）。
 */
export type DobermanSituation = {
  /** 返事待ちの案。先頭が主操作の相手。 */
  requests: DobermanPendingRequest[]
  tidyNotes: DobermanTidyNote[]
}

type SituationFacts = Pick<DobermanChatContextType, "tidyStatus">

export function situationOf(facts: SituationFacts, dir: string): DobermanSituation {
  const tidy = facts.tidyStatus[dir]
  const tidyNotes: DobermanTidyNote[] = []
  if (tidy?.status === "checking") tidyNotes.push("tidying")
  if (tidy?.status === "failed") tidyNotes.push("tidy_failed")
  if (tidy?.status === "stopped") tidyNotes.push("tidy_stopped")
  return { requests: pendingRequests(tidy), tidyNotes }
}

/** 整備欄が読む、案件の今の状況（#260）。 */
export function useDobermanSituation(projectDir: string | undefined): DobermanSituation {
  return situationOf(useDobermanChat(), projectDir ?? "")
}
