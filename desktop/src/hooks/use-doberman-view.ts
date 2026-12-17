import { useCallback, useRef, useState } from "react"
import { targetProblem, type DobermanKeyContextSize, type DobermanOverview, type DobermanProposalCheck, type DobermanProposalLedger } from "@/lib/doberman"
import { jobRunning, proposalRevisionOf, type DobermanJob, type DobermanTurn } from "@/lib/doberman-jobs"
import { pendingRequests, useDobermanChat, type DobermanChatContextType, type DobermanPendingRequest } from "@/hooks/useDobermanChat"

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
  /** 更新案を公開したと画面が知った。読み直しを待たずに返事待ちへ載せる。 */
  const proposalPublished = useCallback((dir: string, chatKey: string, revision?: string) => {
    advance(dir)
    setLedgers(prev => {
      const waiting = (prev[dir]?.waiting ?? []).filter(row => row.kind !== "proposal")
      return { ...prev, [dir]: { waiting: [...waiting, { kind: "proposal", chat_key: chatKey, consent: "apply", revision }] } }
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

/** 提案のロックを使っている処理。working は案の作成・修正（返信の処理）、dismissing は見送り。 */
type DobermanProposalBlock = "working" | "dismissing"

export type DobermanProposalNote = "tidying" | "tidy_failed" | "tidy_stopped" | "none" | Exclude<DobermanProposalCheck, "no_proposal">

/**
 * 案件の今の状況と、できる操作（#260）。整備欄と提案チャットはどちらもこれを読み、画面では判断し直さない。
 * 保存する状態ではなく、実行中の整備・直近の記録・台帳・会話の job から毎回導出する。
 */
export type DobermanSituation = {
  /**
   * 主表示。maintaining（整備中）→ awaiting（確認待ち）→ maintained（整備済み）の順に優先する。maintained は直近の
   * 整備が提案の処理まで含めて成功し、確認待ちの案が無いことを確かめられたときだけ。どれでもなければ無く、画面は状況だけを示す。
   */
  headline?: "maintaining" | "awaiting" | "maintained"
  /** 返事待ちの案。先頭が主操作の相手。 */
  requests: DobermanPendingRequest[]
  /**
   * 提案の判定と作成の案内（整理案 → 更新案の順）。返事待ちの案は requests が示すので含めない。none（案なし）は、判定がそう答え、ほかの案も
   * 到達時の問い合わせも残っていないときだけ。整備済みなら言い直さず、問い合わせや本体が失敗・停止で終わったときは言い切らない。
   */
  proposalNotes: DobermanProposalNote[]
  /** 到達時の問い合わせ中。前回の記録を今の結果として見せず、手動の整備も受け付けない（終われば押せる）。 */
  checking: boolean
  /**
   * 「提案を確認する」を押せるか（Issue #315）。到達時の問い合わせ中・提案の判定中・案の作成中・返事待ちの案があるときは
   * 押せない（返事待ちがあれば CLI は新しい案を作らない）。資料の整備中かは見ない。
   */
  canCheckProposals: boolean
  /** 更新案を見送れない理由。 */
  dismissBlock?: DobermanProposalBlock
  /** この会話から送れない理由。提案の会話が、ほかの会話・見送りとロックを取り合うときだけ（通常の会話は止めない）。 */
  replyBlock: (chatKey: string, turns: readonly DobermanTurn[]) => DobermanProposalBlock | undefined
}

type SituationFacts = Pick<DobermanChatContextType,
  "jobs" | "pending" | "generating" | "dismissing" | "proposalStatus" | "tidyStatus" | "autoPatrols" | "lastPatrols" | "overviews">

export function situationOf(facts: SituationFacts, dir: string): DobermanSituation {
  const proposal = facts.proposalStatus[dir]
  const tidy = facts.tidyStatus[dir]
  const last = facts.lastPatrols[dir]
  const requests = pendingRequests(proposal, tidy)
  const checking = last?.checking === true

  const pendingKey = proposal?.status === "reply_pending" ? proposal.chatKey : undefined
  const isProposalChat = (chatKey: string, turns: readonly DobermanTurn[]) =>
    chatKey === pendingKey || proposalRevisionOf(turns) !== undefined
  const replying = (job: DobermanJob) => job.projectDir === dir && jobRunning(job) && isProposalChat(job.chatKey, job.turns)
  const worker = facts.generating[dir]?.proposal
    ?? (pendingKey && facts.pending[pendingKey] ? pendingKey : Object.values(facts.jobs).find(replying)?.chatKey)
  const dismissBlock = facts.dismissing[dir] ? "dismissing" : worker ? "working" : undefined

  // 整備済みは、本体・更新案・整理案の 3 つの終わり方に問題が無く、確認待ちの案も無いと分かるときだけ。
  const targets = last?.run?.outcome === "done" ? Object.values(last.run.targets) : []
  const bodyDone = !checking && !last?.failed && !last?.external && targets.length > 0 && !targets.some(targetProblem)
  // 更新案が無いと言えるのは、判定がそう答えたか、判定は無いが台帳を読み終えたとき。整理案は、あれば値がある。
  const proposalDone = proposal ? proposal.status === "no_proposal" || proposal.status === "baseline" : !!facts.overviews[dir]
  const headline = facts.autoPatrols[dir] ? "maintaining" : requests.length > 0 ? "awaiting" : bodyDone && proposalDone && !tidy ? "maintained" : undefined

  const proposalNotes: DobermanProposalNote[] = []
  if (tidy?.status === "checking") proposalNotes.push("tidying")
  else {
    if (tidy?.status === "failed") proposalNotes.push("tidy_failed")
    if (tidy?.status === "stopped") proposalNotes.push("tidy_stopped")
    if (proposal?.status === "no_proposal") {
      if (!tidy && !checking && !last?.failed && !last?.ended && headline !== "maintained") proposalNotes.push("none")
    } else if (proposal && proposal.status !== "reply_pending") proposalNotes.push(proposal.status)
  }
  return {
    headline,
    requests,
    proposalNotes,
    checking,
    canCheckProposals: !checking && requests.length === 0 && proposal?.status !== "checking" && tidy?.status !== "checking",
    dismissBlock,
    replyBlock: (chatKey, turns) => {
      const ownReply = dismissBlock === "working" && worker === chatKey // 自分の処理は入力欄の実行中が示す
      return !ownReply && isProposalChat(chatKey, turns) ? dismissBlock : undefined
    },
  }
}

/** 整備欄と提案チャットが共有する、案件の今の状況（#260）。 */
export function useDobermanSituation(projectDir: string | undefined): DobermanSituation {
  return situationOf(useDobermanChat(), projectDir ?? "")
}
