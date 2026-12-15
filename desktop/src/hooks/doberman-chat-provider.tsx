import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import {
  DOBERMAN_RECENTLY_CHECKED, DOBERMAN_SNIFF_TARGETS, deleteDobermanChat, runDobermanAutoPatrol, runDobermanContextProposalStart,
  runDobermanChatTurns, runDobermanDismissProposal, runDobermanListChats, runDobermanPatrol, runDobermanPatrolDue, runDobermanPatrolStopped, runDobermanSniff,
  type DobermanConversation, type DobermanHistory, type DobermanKeyContextSize, type DobermanSavedTurn, type DobermanMinutesStatus, type DobermanPatrolAllResult, type DobermanPatrolLimit, type DobermanPatrolResult,
  type DobermanProposalCheck, type DobermanProposalLedger, type DobermanSniffTarget,
} from "@/lib/doberman"
import { closeDobermanChat, forgetDobermanChat, jobRunning, listDobermanJobs, mergeSnapshot, newKey, sendDobermanContextProposal, sendDobermanPrompt, startDobermanChat, stopDobermanTurn, type DobermanJob } from "@/lib/doberman-jobs"
import { useListenSession } from "@/hooks/useListenSession"
import { useMinutesJob } from "@/hooks/useMinutesJob"
import { useOptionalWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { appendAppLog } from "@/lib/app-log"
import { REPO_ROOT } from "@/lib/repoRoot"
import { DobermanChatContext, savedBodyReady, type DobermanChatContextType, type DobermanLastPatrol, type DobermanManualPatrol, type DobermanPatrolCheck, type DobermanPatrolJob, type DobermanProposalStatus, type DobermanTidyStatus, type DobermanSavedTurnsEntry, type HistoryRefreshReason } from "@/hooks/useDobermanChat"

type SavedTurnsState = { stamp: string; loading: boolean; turns?: DobermanSavedTurn[]; complete?: boolean; error?: string }

/** tidyRunning は、開いたときに裏で起動した整理の会話で、最初のターンが終わるまでの鍵（#3735）。 */
type HistoryEntry = { loading: boolean; data?: DobermanHistory; error?: string }
/** 動いている数え直し 1 本（#209）。引き受けた要求の範囲（from〜upTo。upTo は起動したときの要求番号）。 */
type SniffRun = { from: number; upTo: number }
type ProposalState = { check?: DobermanProposalCheck; ledger?: DobermanProposalLedger; tidyRunning?: string | null }

function tidyStatusOf({ ledger, tidyRunning }: ProposalState): DobermanTidyStatus | undefined {
  if (tidyRunning) return { status: 'checking' }
  const waiting = waitingOf(ledger, 'tidy')
  if (waiting) return { status: 'proposed', chatKey: waiting.chat_key, consent: waiting.consent }
}

const waitingOf = (ledger: DobermanProposalLedger | undefined, kind: 'proposal' | 'tidy') => ledger?.waiting.find(row => row.kind === kind)

function proposalStatusOf({ check, ledger }: ProposalState): DobermanProposalStatus | undefined {
  const waiting = waitingOf(ledger, 'proposal')
  if (waiting) return { status: 'reply_pending', chatKey: waiting.chat_key, consent: waiting.consent, revision: waiting.revision }
  if (check) return { status: check }
  if (ledger) return { status: ledger.checkFailed ? 'failed' : 'no_proposal' }
}

/** Distributes application-owned snapshots. Unmount never closes a process. */
export function DobermanChatProvider({ children }: { children: ReactNode }) {
  const [jobs, setJobs] = useState<Record<string, DobermanJob>>({})
  const jobsRef = useRef(jobs)
  const [selected, setSelected] = useState<Record<string, string>>({})
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [pending, setPending] = useState<Record<string, string>>({})
  const requests = useRef(new Set<string>())
  const cancelled = useRef(new Set<string>())
  const restored = useRef(new Set<string>())
  // 削除した会話の鍵。job の取り込み（accept）は ref で、表示は state で除く（#180。一覧の全件は読み直さない）。
  const deleted = useRef(new Set<string>())
  const [deletedKeys, setDeletedKeys] = useState<ReadonlySet<string>>(() => new Set())
  const [minutes, setMinutes] = useState<Record<string, DobermanMinutesStatus>>({})
  // 基本文脈の字数は、数え直しと開いたときの判定のうち後に届いた方を案件ごとに出す（#224）。
  const [keyContexts, setKeyContexts] = useState<DobermanChatContextType["keyContexts"]>({})
  const putKeyContext = useCallback((projectDir: string, size: DobermanKeyContextSize | undefined) => {
    if (size) setKeyContexts(prev => ({ ...prev, [projectDir]: size }))
  }, [])
  const [proposals, setProposals] = useState<Record<string, ProposalState>>({})
  const proposalRuns = useRef(new Map<string, string | null>())
  const updateProposal = useCallback((dir: string, patch: ProposalState) => {
    setProposals(prev => ({ ...prev, [dir]: { ...prev[dir], ...patch } }))
  }, [])
  const proposalStatus = useMemo<DobermanChatContextType["proposalStatus"]>(() =>
    Object.fromEntries(Object.entries(proposals).map(([dir, proposal]) => [dir, proposalStatusOf(proposal)])), [proposals])
  const tidyStatus = useMemo<DobermanChatContextType["tidyStatus"]>(() =>
    Object.fromEntries(Object.entries(proposals).map(([dir, proposal]) => [dir, tidyStatusOf(proposal)])), [proposals])
  const tidyRuns = useRef(new Map<string, string>())
  // 更新案に返事が届いたら、開いたときと同じ判定をすぐ走らせる（#3735 B）。判定の関数は下で決まるので ref で渡す。
  const arrivalCheck = useRef<(projectDir: string) => Promise<void>>(async () => {})
  const resolvedTurns = useRef(new Set<string>())
  const markProposalWaiting = useCallback((dir: string, chatKey: string, revision?: string) => {
    setProposals(prev => {
      const waiting = (prev[dir]?.ledger?.waiting ?? []).filter(row => row.kind !== 'proposal')
      return { ...prev, [dir]: { ...prev[dir], ledger: { waiting: [...waiting, { kind: 'proposal', chat_key: chatKey, consent: 'apply', revision }], checkFailed: false } } }
    })
  }, [])
  const [histories, setHistories] = useState<Record<string, HistoryEntry>>({})
  // 一覧の取得状態の正本。CLI を起動する前に同期で読み書きし、同じ案件の取得を重ねない（#189）。state は描画用の写しで、
  // 書くのは putHistory だけにする。
  const historiesRef = useRef(histories)
  const putHistory = useCallback((projectDir: string, update: (entry: HistoryEntry | undefined) => HistoryEntry) => {
    historiesRef.current = { ...historiesRef.current, [projectDir]: update(historiesRef.current[projectDir]) }
    setHistories(historiesRef.current)
  }, [])
  // 会話ごとの保存済みの本文（#183）。一覧とは別に、選んだ会話だけ読む。鍵は `projectDir::chatKey`、stamp は読んだときの
  // 一覧のターン数と最後のターンで、一覧が変わった会話だけ読み直す。seq は応答の逆転を、deleted は削除後の復活を防ぐ。
  const [savedTurns, setSavedTurns] = useState<Record<string, SavedTurnsState>>({})
  const savedTurnsSeq = useRef<Record<string, number>>({})
  const statusSeqRef = useRef<Record<string, number>>({})
  // 整備（`patrol`、#3208）。議事録化（MinutesJobProvider）と同じく実行の寿命をここで持ち、止めるのは停止の操作だけ。
  // seq は止めた・次の実行に替わった後に届く旧プロセスの知らせで、今の実行を壊さないために使う。
  const [patrols, setPatrols] = useState<DobermanChatContextType["patrols"]>({})
  // 動いている数え直し（#209）。同じ案件では高々 1 本。終わったとき（成功・失敗とも）に要求番号（statusSeqRef）が
  // upTo より進んでいれば、その間の要求をまとめて 1 回だけ取り直す。取り直しの要否は要求番号だけから決める。
  const sniffRuns = useRef<Record<string, SniffRun>>({})
  // 件数は確定した分から出す（#3434）。実行は案件ごとに 1 本ずつなので、捨てるのは終わった実行から遅れて届いた
  // 途中経過・提案だけ（current）。プロジェクトごとに持つので、ほかのプロジェクトの結果とも混ざらない。
  const startSniff = useCallback(function start(projectDir: string, from: number) {
    const run: SniffRun = { from, upTo: statusSeqRef.current[projectDir] }
    sniffRuns.current[projectDir] = run
    const current = () => sniffRuns.current[projectDir] === run
    // この実行を始めた後に、別の取り直しが頼まれたか。
    const requestedSince = () => statusSeqRef.current[projectDir] > run.upTo
    const log = projectLog("doberman-sniff", projectDir)
    const startedAt = performance.now()
    let latest: DobermanMinutesStatus | undefined
    // 計測（#3434 AC-4）: 操作から最初の結果・全件の描画まで。performance の entry だけで、どこにも送らない。
    const measure = (name: string) =>
      requestAnimationFrame(() => performance.measure(name, { start: startedAt, end: performance.now(), detail: { seq: from } }))
    const show = (status: DobermanMinutesStatus) => {
      if (latest === undefined) measure("doberman-sniff-first-result")
      latest = status
      setMinutes(prev => ({ ...prev, [projectDir]: status }))
      putKeyContext(projectDir, status.key_context)
    }
    const finish = (outcome: string, detail = "") => {
      log(`${outcome} from=${from} duration_ms=${Math.round(performance.now() - startedAt)}${detail}`)
      delete sniffRuns.current[projectDir]
      if (!requestedSince()) return
      log(`rerun from=${run.upTo + 1}`)
      start(projectDir, run.upTo + 1)
    }
    runDobermanSniff({
      repoRoot: REPO_ROOT, projectDir,
      onProgress: status => { if (current()) show(status) },
      // 読み始めた後に取り直しが頼まれていれば、この実行の提案情報は古いので採らない（解決済みの提案を戻さない。次の
      // 実行が出す）。開いたときの判定（checkArrival）と同じく、要求番号が進んだかで見る。
      onProposalLedger: ledger => { if (current() && !requestedSince()) updateProposal(projectDir, { ledger }) },
    }).then(status => {
      show(status)
      measure("doberman-sniff-complete")
      // 終わった整備の後で件数を取り直した。その結果は今の件数と合わないことがあるので「前回の結果」にする（#3258）。
      // この実行が引き受けた要求（from 以降）で頼まれた整備は、この実行が反映しているので「前回の結果」にしない（#209）。
      setPatrols(prev => {
        const jobs = prev[projectDir]
        if (!jobs) return prev
        const aged = Object.entries(jobs).filter(([, job]) => job && !job.previous && job.countSeq !== undefined && job.countSeq < from)
        return aged.length === 0 ? prev
          : { ...prev, [projectDir]: { ...jobs, ...Object.fromEntries(aged.map(([target, job]) => [target, { ...job!, previous: true }])) } }
      })
      finish("completed")
    }).catch((error: unknown) => {
      // 完了しなかったことを画面に残す。この実行の途中経過があればそれに、無ければ前回の結果に添える（前回の件数は消さない）。
      const reason = errorText(error)
      setMinutes(prev => {
        const previous = latest === undefined ? prev[projectDir] : undefined
        const base = latest ?? previous ?? { unreviewed: [], pending: [...DOBERMAN_SNIFF_TARGETS] }
        return { ...prev, [projectDir]: { ...base, failed: { reason, previous: previous !== undefined } } }
      })
      finish("failed", ` detail=${reason}`)
    })
  }, [updateProposal, putKeyContext])
  // 数え直しを頼む。同じ案件の数え直しが動いていれば起動せず、終わった後の 1 回にまとめる（#209。何度頼まれても 1 回）。
  // 番号は要求ごとに進め、整備の countSeq と開いたときの判定（判定中に別の読み取りが頼まれたか）が使う。
  const refreshMinutes = useCallback((projectDir: string) => {
    const seq = (statusSeqRef.current[projectDir] ?? 0) + 1
    statusSeqRef.current[projectDir] = seq
    const log = projectLog("doberman-sniff", projectDir)
    const running = sniffRuns.current[projectDir]
    if (!running) {
      log(`started seq=${seq}`)
      return startSniff(projectDir, seq)
    }
    log(`coalesced seq=${seq} running_from=${running.from} rerun_from=${running.upTo + 1}`)
  }, [startSniff])
  const patrolRuns = useRef<Record<string, { seq: number; cancel: () => void; stopRequested: boolean }>>({})
  // 一括整備（自動 #3489・手動 #226）の実行。同じプロジェクトの対象別の整備と重ねない。
  const autoPatrolRuns = useRef<Record<string, { cancel: () => void; stopRequested: boolean; manual: boolean }>>({})
  const patrolSeq = useRef(0)
  /** 1 実行の表示を差し替える。update が undefined を返したら変えない。 */
  const updatePatrol = useCallback((projectDir: string, target: DobermanSniffTarget,
    update: (current: DobermanPatrolJob | undefined) => DobermanPatrolJob | undefined) => {
    setPatrols(prev => {
      const next = update(prev[projectDir]?.[target])
      return next ? { ...prev, [projectDir]: { ...prev[projectDir], [target]: next } } : prev
    })
  }, [])
  // 取得中の案件には次の取得を起動しない。reason が first なら取得済み（空を含む）の一覧を使い回し、失敗だけの案件は
  // 取り直す（#189）。判断は applog の `[doberman-history]` に残す。
  const refreshHistory = useCallback((projectDir: string, reason: HistoryRefreshReason = "retry") => {
    const log = projectLog("doberman-history", projectDir)
    const entry = historiesRef.current[projectDir]
    if (entry?.loading) return log("skipped=loading")
    if (reason === "first" && entry?.data) return log("reused")
    log(`started reason=${reason}`)
    putHistory(projectDir, prev => ({ ...prev, loading: true }))
    runDobermanListChats({ repoRoot: REPO_ROOT, projectDir }).then(data => {
      putHistory(projectDir, () => ({ loading: false, data }))
    }).catch(error => {
      log(`failed detail=${errorText(error)}`)
      putHistory(projectDir, prev => ({ ...prev, loading: false, error: String(error) }))
    })
  }, [putHistory])
  /** 一覧に行がある会話の、行の後に保存したターンを行へ足す。記録のファイル名（run_id）は turnKey と同じ。 */
  const advanceHistoryRow = useCallback((job: DobermanJob) => {
    const conversations = historiesRef.current[job.projectDir]?.data?.conversations
    const index = conversations?.findIndex(c => c.id === job.chatKey) ?? -1
    if (!conversations || index < 0) return
    const row = conversations[index]
    const persisted = job.turns.filter(t => t.result?.history_persisted).map(t => t.turnKey)
    const added = persisted.slice(persisted.indexOf(row.last_run_id) + 1)
    if (added.length === 0) return
    const next = conversations.map((c, i) => i === index ? { ...row, turn_count: row.turn_count + added.length, last_run_id: added.at(-1)! } : c)
    putHistory(job.projectDir, entry => ({ ...entry!, data: { ...entry!.data!, conversations: next } }))
    projectLog("doberman-history", job.projectDir)(`row_advanced added=${added.length}`)
  }, [putHistory])
  const savedTurnsOf = useCallback((projectDir: string, conversation: DobermanConversation) =>
    savedTurnsEntry(savedTurns, projectDir, conversation), [savedTurns])
  const loadSavedTurns = useCallback((projectDir: string, conversation: DobermanConversation) => {
    const { id: chatKey } = conversation
    const stamp = savedTurnsStamp(conversation)
    const id = savedTurnsKey(projectDir, chatKey)
    const seq = (savedTurnsSeq.current[id] ?? 0) + 1
    savedTurnsSeq.current[id] = seq
    const current = () => savedTurnsSeq.current[id] === seq && !deleted.current.has(chatKey)
    setSavedTurns(prev => ({ ...prev, [id]: { ...prev[id], stamp, loading: true, error: undefined } }))
    runDobermanChatTurns({ repoRoot: REPO_ROOT, projectDir, chatKey }).then(({ turns, complete }) => {
      if (current()) setSavedTurns(prev => ({ ...prev, [id]: { stamp, loading: false, turns, complete } }))
    }).catch(error => {
      if (current()) setSavedTurns(prev => ({ ...prev, [id]: { stamp, loading: false, error: errorText(error) } }))
    })
  }, [])
  /** 実行を終える。結果・停止・失敗のどれでも件数を取り直す（書き終えた議事録は止めても残るため）。 */
  const settlePatrol = useCallback((projectDir: string, target: DobermanSniffTarget, seq: number,
    outcome: { result: DobermanPatrolResult } | { error: string }) => {
    const key = `${projectDir}::${target}`
    const run = patrolRuns.current[key]
    if (run?.seq !== seq) return
    delete patrolRuns.current[key]
    refreshMinutes(projectDir)
    const finished = { finishedAt: Date.now(), countSeq: statusSeqRef.current[projectDir] }
    updatePatrol(projectDir, target, current => current && (
      "result" in outcome ? { ...current, ...finished, status: "completed", result: outcome.result }
        : run.stopRequested ? { ...current, ...finished, status: "stopped" } : { ...current, ...finished, status: "failed", error: outcome.error }))
  }, [refreshMinutes, updatePatrol])
  const startPatrol = useCallback((projectDir: string, target: DobermanSniffTarget, limit?: DobermanPatrolLimit) => {
    const key = `${projectDir}::${target}`
    if (patrolRuns.current[key] || autoPatrolRuns.current[projectDir]) return
    const seq = ++patrolSeq.current
    patrolRuns.current[key] = { seq, cancel: () => {}, stopRequested: false }
    updatePatrol(projectDir, target, () => ({ status: "running", startedAt: Date.now() }))
    const run = runDobermanPatrol({
      repoRoot: REPO_ROOT, projectDir, target, limit,
      onResult: result => settlePatrol(projectDir, target, seq, { result }),
      onClose: () => settlePatrol(projectDir, target, seq, { error: "closed_without_result" }),
      onError: error => settlePatrol(projectDir, target, seq, { error: error instanceof Error ? error.message : String(error) }),
    })
    if (patrolRuns.current[key]?.seq === seq) patrolRuns.current[key].cancel = run.cancel
  }, [updatePatrol, settlePatrol])
  const stopPatrol = useCallback((projectDir: string, target: DobermanSniffTarget) => {
    const run = patrolRuns.current[`${projectDir}::${target}`]
    if (!run || run.stopRequested) return
    run.stopRequested = true
    updatePatrol(projectDir, target, current => current && { ...current, status: "stopping" })
    run.cancel()
  }, [updatePatrol])
  // 自動整備（`patrol --auto`、#3489）。時期・繰り返し・止める条件は CLI が持つ。ここは尋ねて、起動して、止めたら記録を頼むだけ。
  const [autoPatrols, setAutoPatrols] = useState<DobermanChatContextType["autoPatrols"]>({})
  // 手動の一括整備（#226）の終わり方。次に押すまで残す。
  const [manualPatrols, setManualPatrols] = useState<DobermanChatContextType["manualPatrols"]>({})
  // 案件ごとの最終確認日時（#225）。到達時の判定と自動整備の完了の知らせが運ぶ値だけを使い、日時のための取得はしない。
  const [patrolChecks, setPatrolChecks] = useState<DobermanChatContextType["patrolChecks"]>({})
  const updatePatrolCheck = useCallback((projectDir: string, patch: DobermanPatrolCheck) => {
    setPatrolChecks(prev => ({ ...prev, [projectDir]: { ...prev[projectDir], ...patch } }))
  }, [])
  // 案件ごとの直近の一括整備（#235）。書くたびに番号を進め、問い合わせを始めた時点の番号（since）から進んでいたら、
  // その答えは古いので捨てる（終わった整備の記録を、先に尋ねていた判定の答えで戻さない）。
  const [lastPatrols, setLastPatrols] = useState<DobermanChatContextType["lastPatrols"]>({})
  const lastPatrolSeq = useRef<Record<string, number>>({})
  const putLastPatrol = useCallback((projectDir: string, update: (prev: DobermanLastPatrol | undefined) => DobermanLastPatrol, since?: number) => {
    const seq = lastPatrolSeq.current[projectDir] ?? 0
    if (since !== undefined && since !== seq) return false
    lastPatrolSeq.current[projectDir] = seq + 1
    setLastPatrols(prev => ({ ...prev, [projectDir]: update(prev[projectDir]) }))
    return true
  }, [])
  // 尋ねている最中の案件と、その答え（reason。尋ねなかった・失敗したら undefined）。同じ案件で重ねて尋ねない。
  const asking = useRef(new Map<string, Promise<string | undefined>>())
  const busy = useCallback((projectDir: string) => Boolean(autoPatrolRuns.current[projectDir]) ||
    Object.keys(patrolRuns.current).some(key => key.startsWith(`${projectDir}::`)), [])
  /** 一括整備を起動する。manual は「今すぐ整備する」（#226。`--all`）、それ以外は到達時の自動整備（`--auto`）。 */
  const startAutoPatrol = useCallback((projectDir: string, manual = false) => {
    const log = autoPatrolLog(projectDir)
    const run = { cancel: () => {}, stopRequested: false, manual }
    autoPatrolRuns.current[projectDir] = run
    setAutoPatrols(prev => ({ ...prev, [projectDir]: { status: "running", startedAt: Date.now(), manual } }))
    log(`started trigger=${manual ? "manual" : "auto"}`)
    let outcome = "closed_without_result"
    let result: DobermanPatrolAllResult | undefined
    let error: string | undefined
    let checkedAt: string | null | undefined
    // プロセスが終わってから片付ける（利用者の停止は、落とした後に記録する）。
    let finishing = false
    const finish = async () => {
      if (finishing || autoPatrolRuns.current[projectDir] !== run) return
      finishing = true
      // 手動の停止を自動整備の当日停止にしないのは CLI が台帳の trigger で決める（#226）。
      let stopRecorded: boolean | 'error' = 'error'
      if (run.stopRequested) {
        try {
          stopRecorded = await runDobermanPatrolStopped({ repoRoot: REPO_ROOT, projectDir })
          log(`stop_recorded recorded=${stopRecorded}`)
        } catch (error) {
          log(`stop_record_failed detail=${errorText(error)}`)
        }
      }
      // 直近の一括整備（#235）。記録が届けばそれに替え、届かずに止めた・失敗したなら前回の記録を今回の結果として見せない。
      // 始めなかった知らせ（記録なし）では変えない。停止の後の対象ごとの結果は、次に開いたときの判定の last が運ぶ。
      const ended: DobermanLastPatrol["ended"] = result?.run ? undefined
        : run.stopRequested ? { status: "stopped", recorded: stopRecorded }
        : result ? undefined : { status: "failed", error: error ?? "closed_without_result" }
      if (result?.run) putLastPatrol(projectDir, () => ({ run: result!.run }))
      else if (ended) putLastPatrol(projectDir, () => ({ ended }))
      delete autoPatrolRuns.current[projectDir]
      setAutoPatrols(prev => { const next = { ...prev }; delete next[projectDir]; return next })
      const status = manual ? manualStatusOf(run.stopRequested, result, error) : undefined
      if (status) setManualPatrols(prev => ({ ...prev, [projectDir]: { status, finishedAt: Date.now(), result, error } }))
      const checked = checkedAt === undefined ? "-" : checkedAt ?? "none"
      log(`finished${status ? ` trigger=manual status=${status}` : ""} outcome=${run.stopRequested ? "stopped" : outcome} checked_at=${checked}`)
      refreshMinutes(projectDir)
    }
    run.cancel = runDobermanAutoPatrol({
      repoRoot: REPO_ROOT, projectDir, manual,
      onResult: next => {
        result = next
        outcome = next.reason ? `${next.outcome} reason=${next.reason}` : next.outcome
        // CLI は確認が片付いたときだけ日時を添える（手動の整備では添えない）。届いたらその場で置き換える（#225）
        if (next.checkedAt !== undefined) {
          checkedAt = next.checkedAt
          updatePatrolCheck(projectDir, { checkedAt })
        }
      },
      onClose: finish,
      onError: failure => { error = errorText(failure); outcome = `failed detail=${error}`; finish() },
    }).cancel
  }, [refreshMinutes, updatePatrolCheck, putLastPatrol])
  // 「今すぐ整備する」（#226）。時期・件数・自動整備の設定を問わず全対象を整備する。動いている整備があれば始めない。
  const startManualPatrol = useCallback((projectDir: string) => {
    if (busy(projectDir)) { autoPatrolLog(projectDir)("manual skipped=busy"); return }
    setManualPatrols(prev => { const next = { ...prev }; delete next[projectDir]; return next })
    startAutoPatrol(projectDir, true)
  }, [busy, startAutoPatrol])
  const stopAutoPatrol = useCallback((projectDir: string) => {
    const run = autoPatrolRuns.current[projectDir]
    if (!run || run.stopRequested) return
    run.stopRequested = true
    setAutoPatrols(prev => prev[projectDir] ? { ...prev, [projectDir]: { ...prev[projectDir], status: "stopping" } } : prev)
    autoPatrolLog(projectDir)("stop_requested")
    run.cancel()
  }, [])
  /**
   * プロジェクトに到達した。動いている整備が無ければ時期を尋ね、時期なら 1 つ起動する。CLI の答えの reason で解決し、
   * 尋ねなかった・失敗したときは undefined（到達による数え直しを省くかの判断に使う、#224）。
   */
  const arrive = useCallback((projectDir: string): Promise<string | undefined> => {
    const log = autoPatrolLog(projectDir)
    if (busy(projectDir)) { log("arrived skipped=busy"); return Promise.resolve(undefined) }
    const inFlight = asking.current.get(projectDir)
    if (inFlight) return inFlight
    log("arrived")
    const since = lastPatrolSeq.current[projectDir] ?? 0
    const answer = runDobermanPatrolDue({ repoRoot: REPO_ROOT, projectDir }).then(({ due, reason, checkedAt, last }) => {
      log(`due due=${due} reason=${reason} checked_at=${checkedAt === undefined ? "-" : checkedAt ?? "none"} last=${last?.run_id ?? "none"}`)
      // CLI は片付いた確認の日時だけを送る。届いたら置き換え、届かなければ前回の日時のまま（#225）。
      updatePatrolCheck(projectDir, checkedAt === undefined ? {} : { checkedAt })
      // 前回の一括整備の記録（#235）。尋ねている間に整備が終わって新しい記録を受け取っていたら、こちらは古いので使わない。
      if (!putLastPatrol(projectDir, () => ({ run: last }), since)) log("last skipped=stale")
      if (due && busy(projectDir)) log("due skipped=busy")
      else if (due) startAutoPatrol(projectDir)
      return reason
    }, (error: unknown) => {
      const detail = errorText(error)
      log(`due_failed detail=${detail}`)
      // 問い合わせの失敗。知っている記録は残し、取得できなかったことを添える（#235）。
      if (!putLastPatrol(projectDir, prev => ({ run: prev?.run, failed: detail }), since)) log("last skipped=stale")
      return undefined
    }).finally(() => asking.current.delete(projectDir))
    asking.current.set(projectDir, answer)
    return answer
  }, [busy, startAutoPatrol, updatePatrolCheck, putLastPatrol])
  const projectPath = useOptionalWorkspaceFocus()?.projectPath ?? null
  const accept = useCallback((snapshots: DobermanJob[]) => {
    if (snapshots.length === 0) return
    const next = { ...jobsRef.current }
    for (const snapshot of snapshots) {
      if (deleted.current.has(snapshot.chatKey)) continue
      const old = next[snapshot.chatKey]
      const job = mergeSnapshot(old, snapshot)
      next[job.chatKey] = job
      const turn = job.turns.at(-1)
      if (proposalRuns.current.get(job.projectDir) === job.chatKey && turn && !jobRunning(job)) {
        proposalRuns.current.delete(job.projectDir)
        const outcome = turn.result?.proposal_outcome
        updateProposal(job.projectDir, { check: outcome === 'published' || outcome === 'no_change' ? 'no_proposal' : 'failed' })
        if (outcome === 'published') markProposalWaiting(job.projectDir, job.chatKey, turn.result?.proposal_revision)
        if (outcome === 'no_change') void closeDobermanChat(job).catch(error => {
          autoPatrolLog(job.projectDir)(`context_proposal_close_failed detail=${errorText(error)}`)
        })
      }
      if (tidyRuns.current.get(job.projectDir) === job.chatKey && turn && !jobRunning(job)) {
        // 最初のターンが終わった。出し終えたかは CLI の台帳が正で、下の数え直し（sniff）で行に載る
        tidyRuns.current.delete(job.projectDir)
        updateProposal(job.projectDir, { tidyRunning: null })
      }
      const resolved = turn?.result?.proposal_outcome
      if (turn && !jobRunning(job) && (resolved === 'applied' || resolved === 'dismissed') && !resolvedTurns.current.has(turn.turnKey)) {
        // 返事で更新案が終わった。反映で基本文脈が変わり、まだ上限を超えていれば、開き直しを待たずに整理の提案を作る
        resolvedTurns.current.add(turn.turnKey)
        const projectDir = job.projectDir
        void arrivalCheck.current(projectDir).then(() => refreshMinutes(projectDir))
      }
      // 閉じた会話の保存済みのターンを、一覧の行（ターン数と最後のターン）へ反映する。行の印が変わるので、次にその会話を
      // 選んだときに本文だけを読み直す。Rust が job を手放した後の再開でも、再開後に足したターンが消えない（#189）。
      if (old && old.connection !== 'closed' && job.connection === 'closed') advanceHistoryRow(job)
      if (old !== job && turn && !jobRunning(job) &&
          (old?.turns.at(-1)?.turnKey !== turn.turnKey || (old && jobRunning(old)))) {
        // 履歴は開いた時点のまま保ち、読み直さない。終わった会話は job から表示する（#180）。
        refreshMinutes(job.projectDir)
      }
      for (const turn of job.turns) {
        if (turn.status === 'not_sent' && !restored.current.has(turn.turnKey)) {
          restored.current.add(turn.turnKey)
          setDrafts(prev => ({ ...prev, [job.chatKey]: [prev[job.chatKey], turn.prompt].filter(Boolean).join('\n') }))
        }
      }
    }
    jobsRef.current = next
    setJobs(next)
  }, [refreshMinutes, updateProposal, markProposalWaiting, advanceHistoryRow])
  useEffect(() => {
    let disposed = false
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try { const snapshots = await listDobermanJobs(jobsRef.current); if (!disposed) { accept(snapshots); setErrors(prev => prev.transport ? { ...prev, transport: "" } : prev) } }
      catch (error) { if (!disposed) setErrors(prev => ({ ...prev, transport: String(error) })) }
      if (!disposed) timer = setTimeout(poll, 100)
    }
    void poll()
    return () => { disposed = true; clearTimeout(timer) }
  }, [accept])
  const select = useCallback((projectDir: string, key: string) => setSelected(prev => ({ ...prev, [projectDir]: key })), [])
  const newChat = useCallback((projectDir: string) => select(projectDir, newKey('sk1')), [select])
  const setDraft = useCallback((key: string, text: string) => setDrafts(prev => ({ ...prev, [key]: text })), [])
  // Resolves whether the action completed, so a confirming dialog can report failure.
  const perform = useCallback(async (projectDir: string, key: string, action: () => Promise<void>) => {
    if (requests.current.has(key)) return false
    requests.current.add(key)
    cancelled.current.delete(key)
    setPending(prev => ({ ...prev, [key]: projectDir }))
    setErrors(prev => ({ ...prev, [key]: '' }))
    try { await action(); return true } catch (error) { setErrors(prev => ({ ...prev, [key]: String(error) })); return false }
    finally { requests.current.delete(key); setPending(prev => { const next = { ...prev }; delete next[key]; return next }) }
  }, [])
  // 送信の直前に読む最新の本文。一覧は putHistory が同期で更新する historiesRef を読む（#189・#188）。
  const savedTurnsRef = useRef(savedTurns)
  useEffect(() => { savedTurnsRef.current = savedTurns }, [savedTurns])
  // 送信を再開の意思表示とする（#188）。保存済み・終了済みの会話は、同じ鍵と保存された backend で再開してから一度だけ送る。
  const send = useCallback((projectDir: string, key: string, text: string, reviewMinutes = false, preserveDraft = false, onSent?: () => void, proposalRevision?: string) => perform(projectDir, key, async () => {
    let job = jobsRef.current[key]
    const savedOf = () => historiesRef.current[projectDir]?.data?.conversations.find(c => c.id === key)
    const saved = savedOf()
    const resuming = !job || job.connection === 'closed'
    // 保存したことのある終了済みの会話は、一覧に載って保存済みの本文が揃うまで再開も送信もしない。一覧が未取得・失敗・
    // 行なしのときも同じ。保存したことのない新しい会話は対象外（#189）。再開の前と送る直前の両方で確かめる。
    const persisted = resuming && !!job?.turns.some(t => t.result?.history_persisted)
    const bodyReady = () => {
      const row = savedOf()
      return row ? savedBodyReady(savedTurnsEntry(savedTurnsRef.current, projectDir, row)) : !persisted
    }
    const notReady = '会話履歴を確かめています。読み終えてから送ってください。'
    if (resuming) {
      if (saved?.resumable === false) throw new Error(`この会話を再開できません: ${saved.resume_reason}`)
      if (!bodyReady()) throw new Error(notReady)
      // 再開は保存済みか、今回起動して閉じた会話だけ。どちらでもなければ新しい会話を起動する。新規会話に黙って切り替えない。
      const existing = !!(job || saved)
      job = await startDobermanChat(projectDir, key, existing, REPO_ROOT, existing ? saved?.backend ?? job?.backend : undefined)
      accept([job])
    }
    if (cancelled.current.has(key)) return
    if (!bodyReady()) throw new Error(notReady)
    const sent = await sendDobermanPrompt(job, text, reviewMinutes, proposalRevision)
    if (!reviewMinutes && !preserveDraft) { setDraft(key, ''); onSent?.() }
    accept([sent])
    if (cancelled.current.has(key)) await stopDobermanTurn(sent)
  }), [perform, accept, setDraft])
  // 開いたときに裏で起動する会話（更新案・整理）。最初のターンを送り、送った後に止められていたら止める。
  const launchBackground = useCallback((projectDir: string, chatKey: string, sendFirst: (job: DobermanJob) => Promise<DobermanJob>) =>
    perform(projectDir, chatKey, async () => {
      const job = await startDobermanChat(projectDir, chatKey, false, REPO_ROOT)
      accept([job])
      if (cancelled.current.has(chatKey)) throw new Error('cancelled before sending')
      const sent = await sendFirst(job)
      accept([sent])
      if (cancelled.current.has(chatKey)) await stopDobermanTurn(sent)
    }), [perform, accept])
  // 開いたときの判定（`doberman context-proposal`）。新しい議事録の更新案と、文字数上限を超えた版の整理の会話を起動する。
  // 返す Promise は判定の結果（または判定の失敗）を反映し終えたら解決し、失敗しない。判定の後の数え直しは呼び出し元
  // （到達・返事）が 1 回だけ決める（#224）。続く会話の起動の成否は判定の状態にだけ出し、数え直しを頼み直さない。
  const checkArrival = useCallback((projectPath: string): Promise<void> => {
    if (proposalRuns.current.has(projectPath)) return Promise.resolve()
    proposalRuns.current.set(projectPath, null)
    updateProposal(projectPath, { check: 'checking' })
    const startSeq = statusSeqRef.current[projectPath]
    const fail = (error: unknown) => {
      proposalRuns.current.delete(projectPath)
      updateProposal(projectPath, { check: 'failed' })
      autoPatrolLog(projectPath)(`context_proposal_start_failed detail=${errorText(error)}`)
    }
    return runDobermanContextProposalStart({ repoRoot: REPO_ROOT, projectDir: projectPath }).then(proposal => {
      // If another read started while start was in flight, only the next sniff may update the ledger.
      const ledger = { waiting: proposal.waiting ?? [], checkFailed: proposal.status === 'failed' }
      const tidy = proposal.tidy_start
      updateProposal(projectPath, {
        check: proposal.status,
        ...(statusSeqRef.current[projectPath] === startSeq && { ledger }),
        ...(tidy && { tidyRunning: tidy.chat_key }),
      })
      putKeyContext(projectPath, proposal.key_context)
      // 文字数上限を超えた版の整理の提案（#3735）。更新案と同じく裏で起動し、最初のターンは CLI が読むだけにする
      if (tidy) {
        tidyRuns.current.set(projectPath, tidy.chat_key)
        void launchBackground(projectPath, tidy.chat_key, job => sendDobermanPrompt(job, tidy.text)).then(launched => {
          if (launched || tidyRuns.current.get(projectPath) !== tidy.chat_key) return
          tidyRuns.current.delete(projectPath)
          updateProposal(projectPath, { tidyRunning: null })
          autoPatrolLog(projectPath)(`context_tidy_start_failed chat=${tidy.chat_key}`)
        })
      }
      if (proposal.status !== 'checking') {
        proposalRuns.current.delete(projectPath)
        return
      }
      const { chat_key: chatKey, title } = proposal
      proposalRuns.current.set(projectPath, chatKey)
      void launchBackground(projectPath, chatKey, job => sendDobermanContextProposal(job, title)).then(launched => {
        if (!launched && proposalRuns.current.get(projectPath) === chatKey) fail('proposal turn did not start')
      })
    }).catch(fail)
  }, [launchBackground, updateProposal, putKeyContext])
  arrivalCheck.current = checkArrival
  // 案件に着いたとき。時期の問い合わせと判定を並べて走らせ、両方の答えがそろってから数え直しを 1 回だけ決める（#224）。
  // 変更なしを確認してから 60 分未満（recently_checked）なら頼まない。時期の判定の失敗・答え無し（整備中）を含む
  // それ以外は従来どおり数え直す。
  const onArrival = useCallback((projectPath: string) => {
    void Promise.all([arrive(projectPath), checkArrival(projectPath)]).then(([reason]) => {
      if (reason === DOBERMAN_RECENTLY_CHECKED) autoPatrolLog(projectPath)(`arrival_sniff skipped=${reason}`)
      else refreshMinutes(projectPath)
    })
  }, [arrive, checkArrival, refreshMinutes])
  // きっかけは選択中のプロジェクトが変わったときだけ（起動時に開くプロジェクトを含む）。タブの切り替え・同じ案件の
  // 選び直しでは projectPath が変わらないので尋ねない（#2584・#2623 の再発を避ける）。
  const projectArrival = useRef<string | null>(null)
  useEffect(() => {
    if (projectArrival.current === projectPath) return
    projectArrival.current = projectPath
    if (projectPath) onArrival(projectPath)
  }, [projectPath, onArrival])

  const cancelPending = useCallback((key: string) => { cancelled.current.add(key) }, [])
  const cancel = useCallback(async (job: DobermanJob) => {
    try { await stopDobermanTurn(job) } catch (error) { setErrors(prev => ({ ...prev, [job.chatKey]: String(error) })) }
  }, [])
  const remove = useCallback((projectDir: string, key: string) => perform(projectDir, key, async () => {
    const job = jobsRef.current[key]
    if (job) await closeDobermanChat(job)
    await deleteDobermanChat({ repoRoot: REPO_ROOT, projectDir, chatKey: key })
    deleted.current.add(key)
    setDeletedKeys(new Set(deleted.current))
    setSavedTurns(prev => { const next = { ...prev }; delete next[savedTurnsKey(projectDir, key)]; return next })
    if (job) await forgetDobermanChat(job)
    delete jobsRef.current[key]
    setJobs({ ...jobsRef.current })
    // Deleting from the list must not move away from the conversation on screen.
    setSelected(prev => prev[projectDir] === key ? { ...prev, [projectDir]: newKey('sk1') } : prev)
    const proposal = proposalStatus[projectDir]
    if (proposal?.status === 'reply_pending' && proposal.chatKey === key) refreshMinutes(projectDir)
  }), [perform, proposalStatus, refreshMinutes])
  // 整備カードの「提案を見送る」（Issue #120）。台帳を更新して表示を取り直すだけで、会話の再開も整理の判定もしない。
  // 版が合わない・返事待ちでない・作成中のときも、最新の台帳を読み直して再判断を促す。
  const dismissProposal = useCallback(async (projectDir: string) => {
    const proposal = proposalStatus[projectDir]
    if (proposal?.status !== 'reply_pending') throw new Error('no proposal is waiting for a reply')
    try {
      return await runDobermanDismissProposal({ repoRoot: REPO_ROOT, projectDir, chatKey: proposal.chatKey, revision: proposal.revision })
    } finally {
      refreshMinutes(projectDir)
    }
  }, [proposalStatus, refreshMinutes])
  // 議事録ができたことを、他の provider の状態を読むだけで検知する。
  const { sessions } = useListenSession()
  const { results } = useMinutesJob()
  const minutesMarks = useMemo(() => {
    const marks: Record<string, string[]> = {}
    const add = (projectDir: string, mark: string) => (marks[projectDir] ??= []).push(mark)
    for (const s of Object.values(sessions)) if (s.minutes?.path) add(s.projectDir, s.minutes.path)
    for (const [projectDir, r] of Object.entries(results)) add(projectDir, `job:${r.version}`)
    return Object.fromEntries(Object.entries(marks).map(([dir, list]) => [dir, list.sort().join("|")]))
  }, [sessions, results])
  // 最初に見た印は、この provider ができる前からある結果なので数え直さない（生成の完了ではない）。その後に現れた・
  // 変わった印は、数えたことの無い案件でも数え直す（到達で数え直しを省いた案件で、最初の議事録ができたとき、#224）。
  const seenMarksRef = useRef<Record<string, string> | null>(null)
  useEffect(() => {
    const initial = seenMarksRef.current === null
    const seenMarks = seenMarksRef.current ??= {}
    for (const [projectDir, mark] of Object.entries(minutesMarks)) {
      const seen = seenMarks[projectDir]
      seenMarks[projectDir] = mark
      if (!initial && seen !== mark) refreshMinutes(projectDir)
    }
  }, [minutesMarks, refreshMinutes])


  // 表示する履歴は、開いた時点の一覧から削除した会話を除いたもの。削除の前に始まった読み取りが後から届いても戻らない（#180）。
  const visibleHistories = useMemo(() => deletedKeys.size === 0 ? histories : Object.fromEntries(Object.entries(histories).map(([dir, entry]) =>
    [dir, entry.data ? { ...entry, data: { ...entry.data, conversations: entry.data.conversations.filter(c => !deletedKeys.has(c.id)) } } : entry])), [histories, deletedKeys])
  const value = { jobs, selected, drafts, errors, pending, histories: visibleHistories, savedTurnsOf, loadSavedTurns, minutes, keyContexts, proposalStatus, tidyStatus, refreshHistory, refreshMinutes, dismissProposal, select, newChat, setDraft, send, cancelPending, cancel, remove, patrols, startPatrol, stopPatrol, autoPatrols, stopAutoPatrol, startManualPatrol, manualPatrols, patrolChecks, lastPatrols }
  return <DobermanChatContext.Provider value={value}>{children}</DobermanChatContext.Provider>
}

/** 自動整備の applog（#3489）。語彙は `doggies doctor doberman` の docstring が正本。 */
/** applog に `[{topic}] {line} project=…` の 1 行を書く。書けなくても処理は止めない。 */
function projectLog(topic: string, projectDir: string) {
  return (line: string) => void appendAppLog(`[${topic}] ${line} project=${projectDir}`).catch(() => {})
}
const autoPatrolLog = (projectDir: string) => projectLog("doberman-auto-patrol", projectDir)

/**
 * 手動の一括整備（#226）の終わり方。CLI は実行中の整備があると reason running で答える（整備した実行の reason は
 * 完了なら無く、未完了なら止まった理由）。完了（done）でも対象の left・rejected は画面が対象ごとに示す。
 */
function manualStatusOf(stopped: boolean, result: DobermanPatrolAllResult | undefined, error: string | undefined): DobermanManualPatrol["status"] {
  if (stopped) return "stopped"
  if (error || !result) return "failed"
  if (result.reason === "running") return "busy"
  return result.outcome === "done" ? "completed" : "unfinished"
}

/** 保存済みの本文の鍵。案件ごとに分け、別の案件の同じ鍵と混ざらないようにする（#183）。 */
function savedTurnsEntry(savedTurns: Record<string, SavedTurnsState>, projectDir: string, conversation: DobermanConversation): DobermanSavedTurnsEntry | undefined {
  const entry = savedTurns[savedTurnsKey(projectDir, conversation.id)]
  return entry && { fresh: entry.stamp === savedTurnsStamp(conversation), loading: entry.loading, turns: entry.turns, complete: entry.complete === true, error: entry.error }
}

function savedTurnsKey(projectDir: string, chatKey: string) {
  return `${projectDir}::${chatKey}`
}

/** 一覧の 1 行から、読込済みの本文がまだ新しいかを見分ける印（ターン数と最後のターン、#183）。 */
function savedTurnsStamp(conversation: Pick<DobermanConversation, 'turn_count' | 'last_run_id'>) {
  return `${conversation.turn_count}:${conversation.last_run_id}`
}

function errorText(error: unknown) {
  return error instanceof Error ? error.message : String(error)
}
