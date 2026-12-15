import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import {
  deleteDobermanChat, runDobermanAutoPatrol, runDobermanContextProposalStart,
  runDobermanChatTurns, runDobermanDismissProposal, runDobermanListChats, runDobermanOverview, runDobermanPatrolDue, runDobermanPatrolStopped,
  type DobermanConversation, type DobermanHistory, type DobermanSavedTurn, type DobermanPatrolAllResult,
  type DobermanProposalCheck, type DobermanProposalLedger, type DobermanProposalStart,
} from "@/lib/doberman"
import { closeDobermanChat, forgetDobermanChat, jobRunning, listDobermanJobs, mergeSnapshot, newKey, sendDobermanContextProposal, sendDobermanPrompt, startDobermanChat, stopDobermanTurn, type DobermanJob } from "@/lib/doberman-jobs"
import { useOptionalWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { useDobermanView } from "@/hooks/use-doberman-view"
import { appendAppLog } from "@/lib/app-log"
import { REPO_ROOT } from "@/lib/repoRoot"
import { DobermanChatContext, pendingRequests, savedBodyReady, type DobermanChatContextType, type DobermanLastPatrol, type DobermanProposalStatus, type DobermanTidyStatus, type DobermanSavedTurnsEntry, type HistoryRefreshReason } from "@/hooks/useDobermanChat"

type SavedTurnsState = { stamp: string; loading: boolean; turns?: DobermanSavedTurn[]; complete?: boolean; error?: string }

/** tidyRunning は、開いたときに裏で起動した整理の会話で、最初のターンが終わるまでの鍵（#3735）。 */
type HistoryEntry = { loading: boolean; data?: DobermanHistory; error?: string }
type ProposalState = { check?: DobermanProposalCheck; tidyRunning?: string | null }
/** 回答の後の判定を起こした経路（applog の reason、#258）。 */
type ReplyReason = 'applied' | 'dismissed' | 'dismiss_button' | 'tidy_answered'

function tidyStatusOf({ tidyRunning }: ProposalState, ledger: DobermanProposalLedger | undefined): DobermanTidyStatus | undefined {
  if (tidyRunning) return { status: 'checking' }
  const waiting = waitingOf(ledger, 'tidy')
  if (waiting) return { status: 'proposed', chatKey: waiting.chat_key, consent: waiting.consent }
}

const waitingOf = (ledger: DobermanProposalLedger | undefined, kind: 'proposal' | 'tidy') => ledger?.waiting.find(row => row.kind === kind)

function proposalStatusOf({ check }: ProposalState, ledger: DobermanProposalLedger | undefined): DobermanProposalStatus | undefined {
  const waiting = waitingOf(ledger, 'proposal')
  if (waiting) return { status: 'reply_pending', chatKey: waiting.chat_key, consent: waiting.consent, revision: waiting.revision }
  if (check) return { status: check }
  if (ledger) return { status: 'no_proposal' }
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
  // 整備欄が出す値（目次・整理ルール・字数・返事待ち）と、どの応答を採るかは useDobermanView が持つ（#237）。
  const { overviews, keyContexts, ledgers, latest, readStarted, readFinished, checkStarted, checkFinished, proposalPublished, proposalResolved } = useDobermanView()
  const [proposals, setProposals] = useState<Record<string, ProposalState>>({})
  const proposalRuns = useRef(new Map<string, string>())
  const updateProposal = useCallback((dir: string, patch: ProposalState) => {
    setProposals(prev => ({ ...prev, [dir]: { ...prev[dir], ...patch } }))
  }, [])
  const statusDirs = useMemo(() => [...new Set([...Object.keys(proposals), ...Object.keys(ledgers)])], [proposals, ledgers])
  const proposalStatus = useMemo<DobermanChatContextType["proposalStatus"]>(() =>
    Object.fromEntries(statusDirs.map(dir => [dir, proposalStatusOf(proposals[dir] ?? {}, ledgers[dir])])), [statusDirs, proposals, ledgers])
  const tidyStatus = useMemo<DobermanChatContextType["tidyStatus"]>(() =>
    Object.fromEntries(statusDirs.map(dir => [dir, tidyStatusOf(proposals[dir] ?? {}, ledgers[dir])])), [statusDirs, proposals, ledgers])
  const tidyRuns = useRef(new Map<string, string>())
  // 返事待ちの案への回答が成功したら、提案の判定を 1 回走らせる（#258。到達・手動と同じ判定で、議事録も読む）。
  // reason はログで起動の理由を分けるだけ。判定の関数は下で決まるので ref で渡す。
  const replyCheck = useRef<(projectDir: string, reason: ReplyReason) => Promise<void>>(async () => {})
  const resolvedTurns = useRef(new Set<string>())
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
  // 整備欄の読み取り（`doberman overview`、#237）。資料を数えないので重ねて起動してよく、単一化も終了後の予約も持たない。
  // 応答を採るかは useDobermanView が決め、ここは起動と記録だけを持つ。
  const refreshOverview = useCallback((projectDir: string) => {
    const gen = readStarted(projectDir)
    const log = projectLog("doberman-overview", projectDir)
    const startedAt = performance.now()
    const elapsed = () => Math.round(performance.now() - startedAt)
    log(`started gen=${gen}`)
    runDobermanOverview({ repoRoot: REPO_ROOT, projectDir }).then(overview => {
      if (readFinished(projectDir, gen, overview)) log(`completed gen=${gen} duration_ms=${elapsed()}`)
      else log(`stale gen=${gen} latest=${latest(projectDir)} duration_ms=${elapsed()}`)
    }).catch((error: unknown) => {
      // 前回の読み取りの結果は消さない（目次・整理ルールは前回のまま出す）。
      log(`failed gen=${gen} duration_ms=${elapsed()} detail=${errorText(error)}`)
    })
  }, [readStarted, readFinished, latest])
  // 一括整備（自動 #3489・手動 #226）の実行。案件ごとに 1 本で、手動の整備もこれだけ（対象別の実行は #236 で撤去）。
  // 起動前に同期で登録するので、連打や遅れて届く自動判定でも重ねて起動しない。
  const autoPatrolRuns = useRef<Record<string, { cancel: () => void; stopRequested: boolean; manual: boolean }>>({})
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
  // 自動整備（`patrol --auto`、#3489）。時期・繰り返し・止める条件は CLI が持つ。ここは尋ねて、起動して、止めたら記録を頼むだけ。
  const [autoPatrols, setAutoPatrols] = useState<DobermanChatContextType["autoPatrols"]>({})
  // 手動の一括整備（#226）の終わり方。次に押すまで残す。
  const [manualPatrolBusy, setManualPatrolBusy] = useState<DobermanChatContextType["manualPatrolBusy"]>({})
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
  // 尋ねている最中の案件。同じ案件で重ねて尋ねない。
  const asking = useRef(new Set<string>())
  const busy = useCallback((projectDir: string) => Boolean(autoPatrolRuns.current[projectDir]), [])
  /**
   * 一括整備を起動する。manual は「今すぐ整備する」（#226。`--all`）、それ以外は到達時の自動整備（`--auto`）。
   * 同じ案件で動いている整備があれば始めない。判定と登録をここで同期に続けて行い、連打や遅れて届く自動判定でも 1 本に保つ（#236）。
   * checkId は自動整備を起こした確認の識別子で、CLI へそのまま渡す（#238）。
   */
  const startAutoPatrol = useCallback((projectDir: string, manual = false, checkId?: string) => {
    const log = autoPatrolLog(projectDir)
    if (busy(projectDir)) { log(`${manual ? "manual" : "due"} skipped=busy`); return false }
    const run = { cancel: () => {}, stopRequested: false, manual }
    autoPatrolRuns.current[projectDir] = run
    // 手動の前回の競合の知らせは、起動を受け付けたときだけ消す。
    if (manual) setManualPatrolBusy(prev => { const next = { ...prev }; delete next[projectDir]; return next })
    setAutoPatrols(prev => ({ ...prev, [projectDir]: { status: "running", startedAt: Date.now(), manual } }))
    log(`started trigger=${manual ? "manual" : "auto"}${manual ? "" : ` check_id=${checkId ?? "-"}`}`)
    let outcome = "closed_without_result"
    let result: DobermanPatrolAllResult | undefined
    let error: string | undefined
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
      const last: DobermanLastPatrol | undefined = result?.run ? { run: result.run }
        : run.stopRequested ? { ended: { status: "stopped", recorded: stopRecorded } }
        : result ? undefined : { ended: { status: "failed", error: error ?? "closed_without_result" } }
      if (last) putLastPatrol(projectDir, () => last)
      delete autoPatrolRuns.current[projectDir]
      setAutoPatrols(prev => { const next = { ...prev }; delete next[projectDir]; return next })
      const status = manual ? manualStatusOf(run.stopRequested, result, error) : undefined
      if (status === "busy") setManualPatrolBusy(prev => ({ ...prev, [projectDir]: true }))
      log(`finished${status ? ` trigger=manual status=${status}` : ""} outcome=${run.stopRequested ? "stopped" : outcome}`)
      // 整備で目次ができる・変わるので読み直す（問題は終了の知らせの記録が運ぶ、#237）。
      refreshOverview(projectDir)
    }
    run.cancel = runDobermanAutoPatrol({
      repoRoot: REPO_ROOT, projectDir, manual, checkId,
      onResult: next => {
        result = next
        outcome = next.reason ? `${next.outcome} reason=${next.reason}` : next.outcome
      },
      onClose: finish,
      onError: failure => { error = errorText(failure); outcome = `failed detail=${error}`; finish() },
    }).cancel
    return true
  }, [busy, refreshOverview, putLastPatrol])
  const stopAutoPatrol = useCallback((projectDir: string) => {
    const run = autoPatrolRuns.current[projectDir]
    if (!run || run.stopRequested) return
    run.stopRequested = true
    setAutoPatrols(prev => prev[projectDir] ? { ...prev, [projectDir]: { ...prev[projectDir], status: "stopping" } } : prev)
    autoPatrolLog(projectDir)("stop_requested")
    run.cancel()
  }, [])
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
        if (outcome === 'published') proposalPublished(job.projectDir, job.chatKey, turn.result?.proposal_revision)
        if (outcome === 'no_change') void closeDobermanChat(job).catch(error => {
          autoPatrolLog(job.projectDir)(`context_proposal_close_failed detail=${errorText(error)}`)
        })
      }
      if (tidyRuns.current.get(job.projectDir) === job.chatKey && turn && !jobRunning(job)) {
        // 最初のターンが終わった。出し終えたかは CLI の台帳が正で、下の読み直し（overview）で行に載る
        tidyRuns.current.delete(job.projectDir)
        updateProposal(job.projectDir, { tidyRunning: null })
      }
      const resolved = turn?.result?.proposal_outcome
      const answered = resolved === 'applied' || resolved === 'dismissed' ? resolved : turn?.result?.tidy_outcome === 'answered' ? 'tidy_answered' : undefined
      let resolvedNow = false
      if (turn && !jobRunning(job) && answered && !resolvedTurns.current.has(turn.turnKey)) {
        // 返事で更新案が終わった・整理案に最初の返事をした。開き直しを待たずに、待たせていた議事録と字数を判定する（#258）
        resolvedTurns.current.add(turn.turnKey)
        resolvedNow = true
        const projectDir = job.projectDir
        if (answered !== 'tidy_answered') proposalResolved(projectDir)
        void replyCheck.current(projectDir, answered).then(() => refreshOverview(projectDir))
      }
      // 閉じた会話の保存済みのターンを、一覧の行（ターン数と最後のターン）へ反映する。行の印が変わるので、次にその会話を
      // 選んだときに本文だけを読み直す。Rust が job を手放した後の再開でも、再開後に足したターンが消えない（#189）。
      if (old && old.connection !== 'closed' && job.connection === 'closed') advanceHistoryRow(job)
      if (!resolvedNow && old !== job && turn && !jobRunning(job) &&
          (old?.turns.at(-1)?.turnKey !== turn.turnKey || (old && jobRunning(old)))) {
        // 履歴は開いた時点のまま保ち、読み直さない。終わった会話は job から表示する（#180）。返事待ちの行は台帳が正なので
        // 整備欄を読み直す（解決した直後は上の判定の後に 1 回だけ読む、#237）。
        refreshOverview(job.projectDir)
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
  }, [refreshOverview, updateProposal, proposalPublished, proposalResolved, advanceHistoryRow])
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
  // 提案の判定の答え（`patrol --due` の proposal・`doberman context-proposal`）を反映し、割り当てた会話（更新案・整理）を
  // 裏で起動する（#249）。判定の後の読み直しは呼び出し元が 1 回だけ行う（#237）。会話の起動の成否は判定の状態にだけ出し、
  // 読み直しを頼み直さない。起動できなかった会話は CLI の台帳に「始まっていない」と残り、次の到達で判定し直される。
  // 同じ案件で生成中の会話があれば、新しく割り当てられた会話は起動しない（重ねない・予約しない）。
  const applyProposal = useCallback((projectPath: string, proposal: DobermanProposalStart, startGen: number | undefined) => {
    const log = autoPatrolLog(projectPath)
    log(`context_proposal status=${proposal.status}${proposal.reason ? ` reason=${proposal.reason}` : ""}`)
    if (proposal.status === 'failed') { updateProposal(projectPath, { check: 'failed' }); return }
    // 判定の間に読み取りや更新案の公開・解決があれば、台帳と字数は採らない（useDobermanView が決める、#237）。
    // 判定の状態と整理の会話の開始は、古くても続ける。
    checkFinished(projectPath, startGen, { waiting: proposal.waiting ?? [] }, proposal.key_context)
    const tidy = proposal.tidy_start
    // 文字数上限を超えた版の整理の提案（#3735）。更新案と同じく裏で起動し、最初のターンは CLI が読むだけにする
    if (tidy && tidyRuns.current.has(projectPath)) log(`context_tidy_start skipped=running chat=${tidy.chat_key}`)
    else if (tidy) {
      tidyRuns.current.set(projectPath, tidy.chat_key)
      updateProposal(projectPath, { tidyRunning: tidy.chat_key })
      void launchBackground(projectPath, tidy.chat_key, job => sendDobermanPrompt(job, tidy.text)).then(launched => {
        if (launched || tidyRuns.current.get(projectPath) !== tidy.chat_key) return
        tidyRuns.current.delete(projectPath)
        updateProposal(projectPath, { tidyRunning: null })
        log(`context_tidy_start_failed chat=${tidy.chat_key}`)
      })
    }
    // waiting は返事待ちの案があるので作らなかった（#258）。返事待ちは台帳の行が出すので、新しい提案は無い扱い
    if (proposal.status !== 'checking') { updateProposal(projectPath, { check: proposal.status === 'waiting' ? 'no_proposal' : proposal.status }); return }
    const { chat_key: chatKey, title } = proposal
    if (proposalRuns.current.has(projectPath)) { log(`context_proposal_start skipped=running chat=${chatKey}`); return }
    updateProposal(projectPath, { check: 'checking' })
    proposalRuns.current.set(projectPath, chatKey)
    void launchBackground(projectPath, chatKey, job => sendDobermanContextProposal(job, title)).then(launched => {
      if (launched || proposalRuns.current.get(projectPath) !== chatKey) return
      proposalRuns.current.delete(projectPath)
      updateProposal(projectPath, { check: 'failed' })
      log(`context_proposal_start_failed chat=${chatKey}`)
    })
  }, [launchBackground, updateProposal, checkFinished])
  // 提案の判定を単独で起動する（`doberman context-proposal`）。手動の「今すぐ整備する」と、返事待ちの案への回答の後
  // （reply）が使う。判定は到達と同じで、何を作るかは CLI だけが決める（#249・#258）。生成中の会話があれば判定せず、
  // 予約もしない（未処理の議事録は次の判定で拾う）。返す Promise は失敗しない。
  const checkProposals = useCallback((projectPath: string, trigger: 'manual' | 'reply', reason?: ReplyReason): Promise<void> => {
    const log = autoPatrolLog(projectPath)
    const label = `trigger=${trigger}${reason ? ` reason=${reason}` : ""}`
    if (proposalRuns.current.has(projectPath) || tidyRuns.current.has(projectPath)) {
      log(`context_proposal ${label} skipped=running`)
      return Promise.resolve()
    }
    log(`context_proposal ${label} started`)
    const startGen = checkStarted(projectPath)
    return runDobermanContextProposalStart({ repoRoot: REPO_ROOT, projectDir: projectPath, trigger })
      .then(proposal => applyProposal(projectPath, proposal, startGen))
      .catch((error: unknown) => {
        updateProposal(projectPath, { check: 'failed' })
        log(`context_proposal_check_failed ${label} detail=${errorText(error)}`)
      })
  }, [applyProposal, updateProposal, checkStarted])
  replyCheck.current = (projectPath, reason) => checkProposals(projectPath, 'reply', reason)
  // 「今すぐ整備する」（#226）。時期・件数・自動整備の設定を問わず全対象を整備し、提案の要否も 1 回判定する（#249）。
  // 整備を始めなかった（同じ案件で処理中）ときは判定もしない。自動整備の設定・当日停止・確認の時刻は変えない。
  // 整備欄の読み直しは整備の終わりの 1 回だけ（#237）。返事待ちと字数は判定の答えが運ぶ。
  const startManualPatrol = useCallback((projectDir: string) => {
    if (startAutoPatrol(projectDir, true)) void checkProposals(projectDir, 'manual')
  }, [startAutoPatrol, checkProposals])
  /**
   * プロジェクトに到達した。動いている整備が無ければ時期を尋ね、時期なら 1 つ起動する。同じ案件で重ねて尋ねない。
   * 時期の答えに提案の判定（proposal）が載っていれば、それを反映して会話を起動する。載せるか（60 分・自動整備の設定・
   * 当日停止・処理中）は CLI だけが決める（#249）。返す Promise は答え（または失敗）を反映し終えたら解決し、失敗しない。
   */
  const arrive = useCallback((projectDir: string): Promise<void> => {
    const log = autoPatrolLog(projectDir)
    if (busy(projectDir)) { log("arrived skipped=busy"); return Promise.resolve() }
    if (asking.current.has(projectDir)) return Promise.resolve()
    log("arrived")
    asking.current.add(projectDir)
    const since = lastPatrolSeq.current[projectDir] ?? 0
    const startGen = checkStarted(projectDir)
    return runDobermanPatrolDue({ repoRoot: REPO_ROOT, projectDir }).then(({ due, reason, checkId, last, proposal }) => {
      log(`due due=${due} reason=${reason} check_id=${checkId ?? "-"} last=${last?.run_id ?? "none"} proposal=${proposal?.status ?? "-"}`)
      // 前回の一括整備の記録（#235）。尋ねている間に整備が終わって新しい記録を受け取っていたら、こちらは古いので使わない。
      if (!putLastPatrol(projectDir, () => ({ run: last }), since)) log("last skipped=stale")
      // 判定から起こす自動整備へ同じ確認の識別子を渡す。正常に終えたかの判定は CLI が持つ（#238）
      if (due) startAutoPatrol(projectDir, false, checkId)
      if (proposal) applyProposal(projectDir, proposal, startGen)
    }, (error: unknown) => {
      const detail = errorText(error)
      log(`due_failed detail=${detail}`)
      // 問い合わせの失敗。知っている記録は残し、取得できなかったことを添える（#235）。
      if (!putLastPatrol(projectDir, prev => ({ run: prev?.run, failed: detail }), since)) log("last skipped=stale")
    }).finally(() => asking.current.delete(projectDir))
  }, [busy, startAutoPatrol, putLastPatrol, applyProposal, checkStarted])
  // 案件に着いたとき。時期の問い合わせ（提案の判定を含む、#249）の後に、整備欄の読み取りを 1 回だけ行う（#237。表示の
  // ために資料を数えない）。判定を省いた到達でも、返事待ちと字数はこの読み取りで出る。
  const onArrival = useCallback((projectPath: string) => {
    void arrive(projectPath).then(() => refreshOverview(projectPath))
  }, [arrive, refreshOverview])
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
    // 返事待ちの会話（更新案・整理）を消したら、台帳の答えに替える（#237）。
    if (pendingRequests(proposalStatus[projectDir], tidyStatus[projectDir]).some(request => request.chatKey === key)) refreshOverview(projectDir)
  }), [perform, proposalStatus, tidyStatus, refreshOverview])
  // 整備カードの「提案を見送る」（Issue #120）。会話は再開しない。見送れたら、返事での見送りと同じく提案の判定を 1 回
  // 走らせてから整備欄を読み直す（#258）。版が合わない・返事待ちでない・作成中のときは判定せず、最新の台帳を読み直して
  // 再判断を促す。
  const dismissProposal = useCallback(async (projectDir: string) => {
    const proposal = proposalStatus[projectDir]
    if (proposal?.status !== 'reply_pending') throw new Error('no proposal is waiting for a reply')
    let dismissed = false
    try {
      const result = await runDobermanDismissProposal({ repoRoot: REPO_ROOT, projectDir, chatKey: proposal.chatKey, revision: proposal.revision })
      if (result.outcome === 'dismissed') { dismissed = true; proposalResolved(projectDir) }
      return result
    } finally {
      if (dismissed) void checkProposals(projectDir, 'reply', 'dismiss_button').then(() => refreshOverview(projectDir))
      else refreshOverview(projectDir)
    }
  }, [proposalStatus, refreshOverview, proposalResolved, checkProposals])
  // 表示する履歴は、開いた時点の一覧から削除した会話を除いたもの。削除の前に始まった読み取りが後から届いても戻らない（#180）。
  const visibleHistories = useMemo(() => deletedKeys.size === 0 ? histories : Object.fromEntries(Object.entries(histories).map(([dir, entry]) =>
    [dir, entry.data ? { ...entry, data: { ...entry.data, conversations: entry.data.conversations.filter(c => !deletedKeys.has(c.id)) } } : entry])), [histories, deletedKeys])
  const value = { jobs, selected, drafts, errors, pending, histories: visibleHistories, savedTurnsOf, loadSavedTurns, overviews, keyContexts, proposalStatus, tidyStatus, refreshHistory, refreshOverview, dismissProposal, select, newChat, setDraft, send, cancelPending, cancel, remove, autoPatrols, stopAutoPatrol, startManualPatrol, manualPatrolBusy, lastPatrols }
  return <DobermanChatContext.Provider value={value}>{children}</DobermanChatContext.Provider>
}

/** 自動整備の applog（#3489）。語彙は `doggies doctor doberman` の docstring が正本。 */
/** applog に `[{topic}] {line} project=…` の 1 行を書く。書けなくても処理は止めない。 */
function projectLog(topic: string, projectDir: string) {
  return (line: string) => void appendAppLog(`[${topic}] ${line} project=${projectDir}`).catch(() => {})
}
const autoPatrolLog = (projectDir: string) => projectLog("doberman-auto-patrol", projectDir)

/**
 * 手動の一括整備（#226）の終わり方。終了のログに書き、busy だけを画面の知らせに残す（結果は lastPatrols、#235）。CLI は実行中の整備があると reason running で答える（整備した実行の reason は
 * 完了なら無く、未完了なら止まった理由）。完了（done）でも対象の left・rejected は画面が対象ごとに示す。
 */
function manualStatusOf(stopped: boolean, result: DobermanPatrolAllResult | undefined, error: string | undefined) {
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
