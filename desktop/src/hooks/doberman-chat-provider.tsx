import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import {
  deleteDobermanChat, runDobermanAutoPatrol, runDobermanContextProposalStart,
  runDobermanChatTurns, runDobermanDismissProposal, runDobermanListChats, runDobermanOverview, runDobermanPatrolDue, runDobermanPatrolStopped,
  type DobermanConversation, type DobermanHistory, type DobermanSavedTurn, type DobermanPatrolAllResult, type DobermanPatrolRun,
  type DobermanProposalCheck, type DobermanProposalLedger, type DobermanProposalStart,
} from "@/lib/doberman"
import { closeDobermanChat, forgetDobermanChat, jobRunning, listDobermanJobs, mergeSnapshot, newKey, proposalBusy, sendDobermanContextProposal, sendDobermanPrompt, startDobermanChat, stopDobermanTurn, type DobermanJob } from "@/lib/doberman-jobs"
import { useOptionalWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { useDobermanView } from "@/hooks/use-doberman-view"
import { appendAppLog } from "@/lib/app-log"
import { REPO_ROOT } from "@/lib/repoRoot"
import { DobermanChatContext, pendingRequests, savedBodyReady, type DobermanChatContextType, type DobermanLastPatrol, type DobermanManualRejection, type DobermanManualStart, type DobermanProposalStatus, type DobermanTidyEnd, type DobermanTidyStatus, type DobermanSavedTurnsEntry, type HistoryRefreshReason } from "@/hooks/useDobermanChat"

type SavedTurnsState = { stamp: string; loading: boolean; turns?: DobermanSavedTurn[]; complete?: boolean; error?: string }

type HistoryEntry = { loading: boolean; data?: DobermanHistory; error?: string }
/** 裏で生成中の会話（更新案・整理、#3735・#249）の鍵。最初のターンが終わるまで持つ。案件ごとに種類ごとに 1 本（#257）。 */
type GenerationKind = 'proposal' | 'tidy'
type Generating = Partial<Record<GenerationKind, string>>
/**
 * 案件ごとの 1 回の整備（#257）。自動は到達時の時期の問い合わせから始まり、今回の本体・問い合わせに載った提案の判定が
 * 裏で起動した会話（更新案・整理）がすべて終わるまで続く。手動は「今すぐ整備する」から始まり、本体だけを持つ（Issue #315）。
 * 重複の防止・完了・停止はこれだけを見る。
 * pending は終わっていない処理（`due` 問い合わせ・`body` 本体・`chat:<鍵>` 生成）とその止め方（止める手段が
 * 無い処理は持たない）、tasks は今回始めた問い合わせ以外の処理の全部、failed は失敗で終わった処理、notStarted は提案のロックを
 * 取れず始まらなかった生成（#259。成功にも失敗にも数えない）。返事待ち・返信後の整理・「提案を確認する」・通常の会話は含めない。
 */
type PatrolRun = {
  projectDir: string; manual: boolean; startedAt: number; stopRequested: boolean
  pending: Map<string, (() => void) | undefined>; tasks: Set<string>; failed: Set<string>; notStarted: Set<string>
}
/** 処理の終わり方。true は失敗、not_started は始まらなかった（#259）。 */
type TaskEnd = boolean | 'not_started'
/** 問い合わせ以外の処理を始めたか。始めていなければ画面には出さず、手動を断る理由は checking になる。 */
const working = (run: PatrolRun) => run.tasks.size > 0
function registerRun(runs: Record<string, PatrolRun>, projectDir: string, manual: boolean): PatrolRun {
  const run: PatrolRun = { projectDir, manual, startedAt: Date.now(), stopRequested: false, pending: new Map(), tasks: new Set(), failed: new Set(), notStarted: new Set() }
  runs[projectDir] = run
  return run
}
/** 回答の後の判定を起こした経路（applog の reason、#258）。 */
type ReplyReason = 'applied' | 'dismissed' | 'dismiss_button' | 'tidy_answered'

/** 更新案・整理案それぞれの、判定と作成の最後の答え（作成中かは generating、返事待ちかは台帳が持つ）。 */
type Checks = { proposal?: DobermanProposalCheck; tidy?: DobermanTidyEnd }

function tidyStatusOf(check: DobermanTidyEnd | undefined, tidyChat: string | undefined, ledger: DobermanProposalLedger | undefined): DobermanTidyStatus | undefined {
  if (tidyChat) return { status: 'checking' }
  const waiting = waitingOf(ledger, 'tidy')
  if (waiting) return { status: 'proposed', chatKey: waiting.chat_key, consent: waiting.consent }
  if (check) return { status: check }
}

const waitingOf = (ledger: DobermanProposalLedger | undefined, kind: 'proposal' | 'tidy') => ledger?.waiting.find(row => row.kind === kind)

function proposalStatusOf(check: DobermanProposalCheck | undefined, proposalChat: string | undefined, ledger: DobermanProposalLedger | undefined): DobermanProposalStatus | undefined {
  const waiting = waitingOf(ledger, 'proposal')
  if (waiting) return { status: 'reply_pending', chatKey: waiting.chat_key, consent: waiting.consent, revision: waiting.revision }
  if (proposalChat) return { status: 'checking' }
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
  // 送信中（送信の応答を待つ間）のターンの鍵。未送信の結果が先に届いても、入力欄を空けるまで下書きに戻さない（#259）。
  const sending = useRef(new Set<string>())
  // 削除した会話の鍵。job の取り込み（accept）は ref で、表示は state で除く（#180。一覧の全件は読み直さない）。
  const deleted = useRef(new Set<string>())
  const [deletedKeys, setDeletedKeys] = useState<ReadonlySet<string>>(() => new Set())
  // 整備欄が出す値（目次・整理ルール・字数・返事待ち）と、どの応答を採るかは useDobermanView が持つ（#237）。
  const { overviews, keyContexts, ledgers, latest, readStarted, readFinished, checkStarted, checkFinished, proposalPublished, proposalResolved } = useDobermanView()
  const [checks, setChecks] = useState<Record<string, Checks>>({})
  /** 渡した種類の答えだけを替える。整理の undefined は、判定し直せて前の終わり方が要らなくなったこと。 */
  const setCheck = useCallback((dir: string, check: Checks) => setChecks(prev => ({ ...prev, [dir]: { ...prev[dir], ...check } })), [])
  // 生成中の会話の正本。起動の前に同期で読み書きし、同じ案件で重ねない。state は描画用の写しで、書くのは putGenerating だけ。
  const [generating, setGenerating] = useState<Record<string, Generating>>({})
  const generatingRef = useRef(generating)
  /** add なら chatKey を登録する。そうでなければ chatKey が今の生成中のときだけ外して true を返す。 */
  const putGenerating = useCallback((projectDir: string, kind: GenerationKind, chatKey: string, add: boolean) => {
    const current = generatingRef.current[projectDir] ?? {}
    if (!add && current[kind] !== chatKey) return false
    const next = { ...current }
    if (add) next[kind] = chatKey
    else delete next[kind]
    generatingRef.current = { ...generatingRef.current, [projectDir]: next }
    setGenerating(generatingRef.current)
    return true
  }, [])
  const statusDirs = useMemo(() => [...new Set([...Object.keys(checks), ...Object.keys(generating), ...Object.keys(ledgers)])], [checks, generating, ledgers])
  const proposalStatus = useMemo<DobermanChatContextType["proposalStatus"]>(() =>
    Object.fromEntries(statusDirs.map(dir => [dir, proposalStatusOf(checks[dir]?.proposal, generating[dir]?.proposal, ledgers[dir])])), [statusDirs, checks, generating, ledgers])
  const tidyStatus = useMemo<DobermanChatContextType["tidyStatus"]>(() =>
    Object.fromEntries(statusDirs.map(dir => [dir, tidyStatusOf(checks[dir]?.tidy, generating[dir]?.tidy, ledgers[dir])])), [statusDirs, checks, generating, ledgers])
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
  // 一括整備（自動 #3489・手動 #226）。時期・繰り返し・止める条件は CLI が持つ。ここは尋ねて、起動して、止めたら記録を頼むだけ。
  // 案件ごとの 1 回の整備（#257）の正本。起動前に同期で登録するので、連打や遅れて届く答えでも重ねない。
  const patrolRuns = useRef<Record<string, PatrolRun>>({})
  // 画面に出す整備（問い合わせ以外の処理を始めた実行）。書くのは viewRun だけで、patrolRuns から写す。
  const [autoPatrols, setAutoPatrols] = useState<DobermanChatContextType["autoPatrols"]>({})
  const viewRun = useCallback((projectDir: string) => {
    const run = patrolRuns.current[projectDir]
    setAutoPatrols(prev => {
      const view = run && working(run) ? { status: run.stopRequested ? "stopping" as const : "running" as const, startedAt: run.startedAt, manual: run.manual } : undefined
      const old = prev[projectDir]
      if (view?.status === old?.status && view?.startedAt === old?.startedAt) return prev
      const next = { ...prev }
      if (view) next[projectDir] = view
      else delete next[projectDir]
      return next
    })
  }, [])
  /** 処理の始まり。stop は今回の整備を止めるときに呼ぶ、その処理の止め方。 */
  const hold = useCallback((run: PatrolRun, task: string, stop?: () => void) => {
    run.pending.set(task, stop)
    run.tasks.add(task)
    viewRun(run.projectDir)
  }, [viewRun])
  // 案件ごとの直近の一括整備（#235）。書くのは整備の問い合わせと本体の終わりだけで、同じ案件の整備は重ならないので
  // （#257）、先に尋ねた答えが後の本体の記録を戻すことはない。
  const [lastPatrols, setLastPatrols] = useState<DobermanChatContextType["lastPatrols"]>({})
  const putLastPatrol = useCallback((projectDir: string, update: (prev: DobermanLastPatrol | undefined) => DobermanLastPatrol) => {
    setLastPatrols(prev => ({ ...prev, [projectDir]: update(prev[projectDir]) }))
  }, [])
  /** 処理の終わり。最後の処理が終わったら整備を終える。持っていない処理（重ねて届いた知らせ）は何もしない。 */
  const release = useCallback((run: PatrolRun, task: string, end: TaskEnd = false) => {
    if (!run.pending.delete(task)) return
    if (end === 'not_started') run.notStarted.add(task)
    else if (end) run.failed.add(task)
    if (run.pending.size > 0) return
    if (patrolRuns.current[run.projectDir] === run) delete patrolRuns.current[run.projectDir]
    viewRun(run.projectDir)
    const outcome = run.stopRequested ? "stopped" : run.failed.size > 0 ? "failed" : run.notStarted.size > 0 ? "not_started" : working(run) ? "done" : "idle"
    autoPatrolLog(run.projectDir)(`run_finished trigger=${run.manual ? "manual" : "auto"} outcome=${outcome} tasks=${[...run.tasks].join(",") || "-"}${run.failed.size ? ` failed=${[...run.failed].join(",")}` : ""}${run.notStarted.size ? ` not_started=${[...run.notStarted].join(",")}` : ""}`)
  }, [viewRun])
  /**
   * 整備の本体を起動する。manual は「今すぐ整備する」（#226。`--all`）、それ以外は到達時の自動整備（`--auto`）。
   * 重ねないかは呼び出し元の整備（run）が決める。checkId は自動整備を起こした確認の識別子で、CLI へそのまま渡す（#238）。
   */
  const startBody = useCallback((run: PatrolRun, checkId?: string) => {
    const { projectDir, manual } = run
    const log = autoPatrolLog(projectDir)
    // 本体はプロセスを落として止める。片付けを始めた後は落とさない（終わった後の停止は本体の記録を変えない、#257）。
    // 起動より先に登録する（起動がすぐ失敗して片付けても、登録が後から残らない）。止められるのは起動の後なので cancel は決まっている。
    let finishing = false
    const startedAt = Date.now()
    hold(run, "body", () => { if (!finishing) cancel() })
    log(`started trigger=${manual ? "manual" : "auto"}${manual ? "" : ` check_id=${checkId ?? "-"}`}`)
    let outcome = "closed_without_result"
    let result: DobermanPatrolAllResult | undefined
    let error: string | undefined
    // プロセスが終わってから片付ける（利用者の停止は、落とした後に記録する）。
    const finish = async () => {
      if (finishing) return
      finishing = true
      // 本体が終わる前に止められたか。終わった後の停止は本体の記録を変えない（#257）。
      const stopped = run.stopRequested
      // 手動の停止を自動整備の当日停止にしないのは CLI が台帳の trigger で決める（#226）。
      let stopRecorded: boolean | 'error' = 'error'
      if (stopped) {
        try {
          stopRecorded = await runDobermanPatrolStopped({ repoRoot: REPO_ROOT, projectDir })
          log(`stop_recorded recorded=${stopRecorded}`)
        } catch (error) {
          log(`stop_record_failed detail=${errorText(error)}`)
        }
      }
      const last = lastPatrolOf(startedAt, result, stopped, stopRecorded, error)
      if (last) putLastPatrol(projectDir, () => last)
      const status = manual ? manualStatusOf(stopped, result, error) : undefined
      if (status === "busy") putLastPatrol(projectDir, prev => ({ ...prev, external: true }))
      log(`finished${status ? ` trigger=manual status=${status}` : ""} outcome=${stopped ? "stopped" : outcome}`)
      // 整備で目次ができる・変わるので読み直す（問題は終了の知らせの記録が運ぶ、#237）。
      refreshOverview(projectDir)
      release(run, "body", !stopped && (error !== undefined || !result))
    }
    const { cancel } = runDobermanAutoPatrol({
      repoRoot: REPO_ROOT, projectDir, manual, checkId,
      onResult: next => {
        result = next
        outcome = next.reason ? `${next.outcome} reason=${next.reason}` : next.outcome
      },
      onClose: finish,
      onError: failure => { error = errorText(failure); outcome = `failed detail=${error}`; finish() },
    })
  }, [hold, release, refreshOverview, putLastPatrol])
  /**
   * 今回の整備を 1 回の操作で止める（#257）。終わっていない処理を、始めた側が登録した止め方で止める。問い合わせと判定には
   * 止める手段が無いので答えを待ち、その後の起動だけを抑える。止めた処理がすべて終わるまで整備は続く。
   */
  const stopAutoPatrol = useCallback((projectDir: string) => {
    const run = patrolRuns.current[projectDir]
    if (!run || run.stopRequested) return
    run.stopRequested = true
    viewRun(projectDir)
    const log = autoPatrolLog(projectDir)
    log(`stop_requested pending=${[...run.pending.keys()].join(",")}`)
    for (const stop of [...run.pending.values()]) stop?.()
  }, [viewRun])
  /** 整備が起動した会話の最初のターンが終わった（起動できなかったを含む）。整備に属さない会話では何もしない。 */
  const endRunChat = useCallback((projectDir: string, chatKey: string, end: TaskEnd) => {
    const run = patrolRuns.current[projectDir]
    if (run) release(run, `chat:${chatKey}`, end)
  }, [release])
  /** 会話が、止めている途中の整備に属するか。止めた整備の案は、間に合って終わっていても止めたものとして扱う（#260）。 */
  const stoppingChat = useCallback((projectDir: string, chatKey: string) => {
    const run = patrolRuns.current[projectDir]
    return run?.stopRequested === true && run.pending.has(`chat:${chatKey}`)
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
      if (turn && !jobRunning(job) && putGenerating(job.projectDir, 'proposal', job.chatKey, false)) {
        const outcome = turn.result?.proposal_outcome
        const ok = outcome === 'published' || outcome === 'no_change'
        const busy = proposalBusy(turn)
        const stopped = turn.status === 'stopped' || stoppingChat(job.projectDir, job.chatKey)
        setCheck(job.projectDir, { proposal: stopped ? 'stopped' : busy ? 'not_started' : ok ? 'no_proposal' : 'failed' })
        if (busy) {
          // 提案のロックを取れず始まらなかった（#259）。成功にも失敗にもしない。生成の依頼文は下書きに戻さず、解除後に再実行も予約しない（未処理の議事録は次の判定が拾う）
          restored.current.add(turn.turnKey)
          autoPatrolLog(job.projectDir)(`context_proposal_start not_started=busy chat=${job.chatKey}`)
        }
        if (outcome === 'published') proposalPublished(job.projectDir, job.chatKey, turn.result?.proposal_revision)
        if (outcome === 'no_change' || busy) void closeDobermanChat(job).catch(error => {
          autoPatrolLog(job.projectDir)(`context_proposal_close_failed detail=${errorText(error)}`)
        })
        endRunChat(job.projectDir, job.chatKey, busy ? 'not_started' : !ok)
      }
      if (turn && !jobRunning(job) && putGenerating(job.projectDir, 'tidy', job.chatKey, false)) {
        // 最初のターンが終わった。出し終えたかは CLI の台帳が正で、下の読み直し（overview）で行に載る
        const stopped = turn.status === 'stopped' || stoppingChat(job.projectDir, job.chatKey)
        setCheck(job.projectDir, { tidy: stopped ? 'stopped' : turn.status === 'completed' ? undefined : 'failed' })
        endRunChat(job.projectDir, job.chatKey, turn.status !== 'completed')
      }
      const resolved = turn?.result?.proposal_outcome
      let resolvedNow = false
      if (turn && !jobRunning(job) && (resolved === 'applied' || resolved === 'dismissed' || resolved === 'tidy_answered') && !resolvedTurns.current.has(turn.turnKey)) {
        // 返事で更新案が終わった・整理案に最初の返事をした。開き直しを待たずに、待たせていた議事録と字数を判定する（#258）
        resolvedTurns.current.add(turn.turnKey)
        resolvedNow = true
        const projectDir = job.projectDir
        if (resolved !== 'tidy_answered') proposalResolved(projectDir)
        void replyCheck.current(projectDir, resolved).then(() => refreshOverview(projectDir))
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
        // 送信中のターンは、送れて入力欄を空けた後に戻す（先に戻すと空ける処理が戻した文を消す、#259）
        if (turn.status === 'not_sent' && !restored.current.has(turn.turnKey) && !sending.current.has(turn.turnKey)) {
          restored.current.add(turn.turnKey)
          setDrafts(prev => ({ ...prev, [job.chatKey]: [prev[job.chatKey], turn.prompt].filter(Boolean).join('\n') }))
        }
      }
    }
    jobsRef.current = next
    setJobs(next)
  }, [refreshOverview, setCheck, putGenerating, stoppingChat, endRunChat, proposalPublished, proposalResolved, advanceHistoryRow])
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
    const turnKey = newKey('tk1')
    sending.current.add(turnKey)
    let sent: DobermanJob
    try {
      sent = await sendDobermanPrompt(job, text, reviewMinutes, proposalRevision, turnKey)
      if (!reviewMinutes && !preserveDraft) { setDraft(key, ''); onSent?.() }
    } finally { sending.current.delete(turnKey) }
    // 未送信（提案の作成・修正中の busy など）で先に終わっていれば、取り込み済みの新しい job から空けた入力欄へ一度だけ戻る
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
  /**
   * 割り当てられた会話（更新案・整理）を裏で起動する。同じ案件で同じ種類を生成中なら起動しない（重ねない・予約しない）。
   * run があればその整備の処理として最初のターンの終わりまで追い、止められた整備では起動しない（#257）。
   */
  const launchGeneration = useCallback((projectDir: string, kind: GenerationKind, chatKey: string, sendFirst: (job: DobermanJob) => Promise<DobermanJob>, run?: PatrolRun) => {
    const log = autoPatrolLog(projectDir)
    const name = kind === 'proposal' ? 'context_proposal_start' : 'context_tidy_start'
    if (generatingRef.current[projectDir]?.[kind]) { log(`${name} skipped=running chat=${chatKey}`); return }
    if (run?.stopRequested) {
      setCheck(projectDir, { [kind]: 'stopped' })
      log(`${name} skipped=stopped chat=${chatKey}`)
      return
    }
    putGenerating(projectDir, kind, chatKey, true)
    // 生成中の会話は止め、起動中の会話は送る前後で止めさせる（launchBackground が cancelled を見る）。
    if (run) hold(run, `chat:${chatKey}`, () => {
      cancelled.current.add(chatKey)
      const job = jobsRef.current[chatKey]
      if (job && jobRunning(job)) stopDobermanTurn(job).catch(error => log(`stop_chat_failed chat=${chatKey} detail=${errorText(error)}`))
    })
    void launchBackground(projectDir, chatKey, sendFirst).then(launched => {
      if (launched) return
      log(`${name}_failed chat=${chatKey}`)
      if (!putGenerating(projectDir, kind, chatKey, false)) return // ターンの終わりとして処理済み
      setCheck(projectDir, { [kind]: stoppingChat(projectDir, chatKey) ? 'stopped' : 'failed' })
      endRunChat(projectDir, chatKey, true)
    })
  }, [putGenerating, hold, launchBackground, setCheck, stoppingChat, endRunChat])
  // 提案の判定の答え（`patrol --due` の proposal・`doberman context-proposal`）を反映し、割り当てた会話（更新案・整理）を
  // 裏で起動する（#249）。判定の後の読み直しは呼び出し元が 1 回だけ行う（#237）。会話の起動の成否は判定の状態にだけ出し、
  // 読み直しを頼み直さない。起動できなかった会話は CLI の台帳に「始まっていない」と残り、次の到達で判定し直される。
  // 判定が失敗を答えたら true を返す。
  const applyProposal = useCallback((projectPath: string, proposal: DobermanProposalStart, startGen: number | undefined, run?: PatrolRun) => {
    const log = autoPatrolLog(projectPath)
    log(`context_proposal status=${proposal.status}${proposal.reason ? ` reason=${proposal.reason}` : ""}`)
    if (proposal.status === 'failed') { setCheck(projectPath, { proposal: 'failed' }); return true }
    // 判定し直せたので、更新案・整理案の前の終わり方を替える（本体の結果には触れない、#260）。waiting は返事待ちの案が
    // あるので作らなかった（#258）。返事待ちは台帳の行が出すので、新しい提案は無い扱い。止めた整備の判定は案なしと言わない
    setCheck(projectPath, {
      proposal: run?.stopRequested ? 'stopped' : proposal.status === 'waiting' ? 'no_proposal' : proposal.status, tidy: undefined,
    })
    // 判定の間に読み取りや更新案の公開・解決があれば、台帳と字数は採らない（useDobermanView が決める、#237）。
    // 判定の状態と整理の会話の開始は、古くても続ける。
    checkFinished(projectPath, startGen, { waiting: proposal.waiting ?? [] }, proposal.key_context)
    const tidy = proposal.tidy_start
    // 文字数上限を超えた版の整理の提案（#3735）。更新案と同じく裏で起動し、最初のターンは CLI が読むだけにする
    if (tidy) launchGeneration(projectPath, 'tidy', tidy.chat_key, job => sendDobermanPrompt(job, tidy.text), run)
    if (proposal.status !== 'checking') return false
    const { title } = proposal
    launchGeneration(projectPath, 'proposal', proposal.chat_key, job => sendDobermanContextProposal(job, title), run)
    return false
  }, [launchGeneration, setCheck, checkFinished])
  // 案件ごとの、途中の提案の判定（Issue #315）。判定の開始から、答えを反映して割り当てた会話の起動を始めるまで持つ。
  // 次の判定は、最初のターンが始まっていない割り当てを台帳から外すので、この間に重ねると先に割り当てた会話を失う。
  // 起動を始めた後は generatingRef が重複を防ぐ。
  const judging = useRef<Record<string, Promise<void>>>({})
  /** 判定を始め、終わるまで途中として持つ。判定がどう終わっても外す（残すと次の判定と到達が止まったままになる）。 */
  const judge = useCallback((projectDir: string, judgment: Promise<void>) => {
    const settled: Promise<void> = judgment.catch(() => {}).then(() => { if (judging.current[projectDir] === settled) delete judging.current[projectDir] })
    judging.current[projectDir] = settled
    return settled
  }, [])
  /** 途中の判定が終わるのを待つ。待つたびに onWait を呼ぶ。途中の判定が無いときは呼ばない（同期で進める）。 */
  const judged = useCallback(async (projectDir: string, onWait: () => void) => {
    while (judging.current[projectDir]) { onWait(); await judging.current[projectDir] }
  }, [])
  // 提案の判定を単独で起動する（`doberman context-proposal`）。「提案を確認する」（manual）と、返事待ちの案への回答の後
  // （reply）が使い、どちらも整備の 1 回に含めない（Issue #315）。判定は到達と同じで、何を作るかは CLI だけが決める
  // （#249・#258）。途中の判定があれば、manual は判定せず（利用者が押し直せる）、reply は終わるのを待ってから判定する
  // （回答の後の整理の判定を落とさない）。生成中の会話があれば判定せず、予約もしない（未処理の議事録は次の判定で拾う）。
  // 返す Promise は失敗しない。
  const checkProposals = useCallback(async (projectPath: string, reason?: ReplyReason): Promise<void> => {
    const log = autoPatrolLog(projectPath)
    const trigger = reason ? 'reply' : 'manual'
    const label = `trigger=${trigger}${reason ? ` reason=${reason}` : ""}`
    if (judging.current[projectPath]) {
      if (!reason) { log(`context_proposal ${label} skipped=judging`); return }
      await judged(projectPath, () => log(`context_proposal ${label} waited=judging`))
    }
    const running = generatingRef.current[projectPath]
    if (running?.proposal || running?.tidy) { log(`context_proposal ${label} skipped=running`); return }
    log(`context_proposal ${label} started`)
    // 答えが出るまで「提案はありません」と言わない（#260）。答え・失敗・生成の終わりのどれかが必ず置き換える。
    setCheck(projectPath, { proposal: 'checking' })
    const startGen = checkStarted(projectPath)
    return judge(projectPath, runDobermanContextProposalStart({ repoRoot: REPO_ROOT, projectDir: projectPath, trigger })
      .then(proposal => { applyProposal(projectPath, proposal, startGen) })
      .catch((error: unknown) => {
        setCheck(projectPath, { proposal: 'failed' })
        log(`context_proposal_check_failed ${label} detail=${errorText(error)}`)
      }))
  }, [applyProposal, setCheck, checkStarted, judge, judged])
  replyCheck.current = checkProposals
  /** 「提案を確認する」（Issue #315）。資料の整備は起動せず、自動整備の設定・当日停止・確認の時刻も変えない。 */
  const startProposalCheck = useCallback((projectDir: string) => { void checkProposals(projectDir) }, [checkProposals])
  /**
   * 「今すぐ整備する」（#226）。時期・件数・自動整備の設定を問わず全対象を整備する。提案の要否は判定しない（Issue #315。
   * 「提案を確認する」が持つ）。
   * 同じ案件の整備（自動の問い合わせ中を含む）が終わっていなければ受け付けず、理由と再操作できる時点を返す（予約しない、#257）。
   * 自動整備の設定・当日停止・確認の時刻は変えない。整備欄の読み直しは本体の終わりの 1 回だけ（#237）。
   */
  const startManualPatrol = useCallback((projectDir: string): DobermanManualStart => {
    const current = patrolRuns.current[projectDir]
    if (current) {
      const rejection: DobermanManualRejection = { reason: working(current) ? "running" : "checking", retry: "after_finish" }
      autoPatrolLog(projectDir)(`manual skipped=busy reason=${rejection.reason}`)
      return { accepted: false, ...rejection }
    }
    const run = registerRun(patrolRuns.current, projectDir, true)
    startBody(run)
    return { accepted: true }
  }, [startBody])
  /**
   * プロジェクトに到達した。整備が終わっていなければ尋ねない。尋ねている間も整備の 1 回として登録し、同じ案件で重ねない
   * （手動も受け付けない、#257）。時期なら本体を起動し、答えに提案の判定（proposal）が載っていれば反映して会話を起動する。
   * 載せるか（60 分・自動整備の設定・当日停止・処理中）は CLI だけが決める（#249）。途中の提案の判定があれば、終わるのを
   * 待ってから尋ねる（Issue #315。到達を落とすと自動整備の確認ごと飛ぶ）。返す Promise は答え（または失敗）を
   * 反映し終えたら解決し、失敗しない。
   */
  const arrive = useCallback(async (projectDir: string): Promise<void> => {
    const log = autoPatrolLog(projectDir)
    if (!patrolRuns.current[projectDir] && judging.current[projectDir]) await judged(projectDir, () => log("arrived waited=judging"))
    if (patrolRuns.current[projectDir]) { log("arrived skipped=busy"); return }
    log("arrived")
    const run = registerRun(patrolRuns.current, projectDir, false)
    run.pending.set("due", undefined) // 止める手段は無い。問い合わせだけの間は画面に出さない（tasks に入れない）
    putLastPatrol(projectDir, prev => ({ run: prev?.run, ended: prev?.ended, checking: true }))
    const startGen = checkStarted(projectDir)
    return judge(projectDir, runDobermanPatrolDue({ repoRoot: REPO_ROOT, projectDir }).then(({ due, reason, checkId, last, proposal }) => {
      log(`due due=${due} reason=${reason} check_id=${checkId ?? "-"} last=${last?.run_id ?? "none"} proposal=${proposal?.status ?? "-"}`)
      // 前回の一括整備の記録（#235）。
      putLastPatrol(projectDir, prev => ({ ...arrivedPatrolOf(prev?.ended, last), ...(reason === "running" && { external: true }) }))
      // 判定から起こす自動整備へ同じ確認の識別子を渡す。正常に終えたかの判定は CLI が持つ（#238）。止められていたら起動しない
      if (due && run.stopRequested) log("due skipped=stopped")
      else if (due) startBody(run, checkId)
      release(run, "due", proposal ? applyProposal(projectDir, proposal, startGen, run) : false)
    }, (error: unknown) => {
      const detail = errorText(error)
      log(`due_failed detail=${detail}`)
      // 問い合わせの失敗。知っている記録は残し、取得できなかったことを添える（#235）。
      putLastPatrol(projectDir, prev => ({ run: prev?.run, ended: prev?.ended, failed: detail }))
      release(run, "due", true)
    }))
  }, [release, startBody, putLastPatrol, applyProposal, checkStarted, judge, judged])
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
  const [dismissing, setDismissing] = useState<DobermanChatContextType["dismissing"]>({})
  const dismissProposal = useCallback(async (projectDir: string) => {
    const proposal = proposalStatus[projectDir]
    if (proposal?.status !== 'reply_pending') throw new Error('no proposal is waiting for a reply')
    setDismissing(prev => ({ ...prev, [projectDir]: true }))
    const result = await runDobermanDismissProposal({ repoRoot: REPO_ROOT, projectDir, chatKey: proposal.chatKey, revision: proposal.revision })
      .catch((error: unknown) => { refreshOverview(projectDir); throw error })
      .finally(() => setDismissing(prev => ({ ...prev, [projectDir]: false })))
    if (result.outcome !== 'dismissed') { refreshOverview(projectDir); return result }
    proposalResolved(projectDir)
    void checkProposals(projectDir, 'dismiss_button').then(() => refreshOverview(projectDir))
    return result
  }, [proposalStatus, refreshOverview, proposalResolved, checkProposals])
  // 表示する履歴は、開いた時点の一覧から削除した会話を除いたもの。削除の前に始まった読み取りが後から届いても戻らない（#180）。
  const visibleHistories = useMemo(() => deletedKeys.size === 0 ? histories : Object.fromEntries(Object.entries(histories).map(([dir, entry]) =>
    [dir, entry.data ? { ...entry, data: { ...entry.data, conversations: entry.data.conversations.filter(c => !deletedKeys.has(c.id)) } } : entry])), [histories, deletedKeys])
  const value = { jobs, selected, drafts, errors, pending, histories: visibleHistories, savedTurnsOf, loadSavedTurns, overviews, keyContexts, proposalStatus, tidyStatus, generating, dismissing, refreshHistory, refreshOverview, dismissProposal, select, newChat, setDraft, send, cancelPending, cancel, remove, autoPatrols, stopAutoPatrol, startManualPatrol, startProposalCheck, lastPatrols }
  return <DobermanChatContext.Provider value={value}>{children}</DobermanChatContext.Provider>
}

/** 自動整備の applog（#3489）。語彙は `doggies doctor doberman` の docstring が正本。 */
/** applog に `[{topic}] {line} project=…` の 1 行を書く。書けなくても処理は止めない。 */
function projectLog(topic: string, projectDir: string) {
  return (line: string) => void appendAppLog(`[${topic}] ${line} project=${projectDir}`).catch(() => {})
}
const autoPatrolLog = (projectDir: string) => projectLog("doberman-auto-patrol", projectDir)

/**
 * 手動の一括整備（#226）の終わり方。終了のログに書き、busy だけを lastPatrols の external に残す（結果は lastPatrols、#235）。CLI は実行中の整備があると reason running で答える（整備した実行の reason は
 * 完了なら無く、未完了なら止まった理由）。完了（done）でも対象の left・rejected は画面が対象ごとに示す。
 */
function manualStatusOf(stopped: boolean, result: DobermanPatrolAllResult | undefined, error: string | undefined) {
  if (stopped) return "stopped"
  if (error || !result) return "failed"
  if (result.reason === "running") return "busy"
  return result.outcome === "done" ? "completed" : "unfinished"
}

/**
 * 本体の終わりで直近の一括整備（#235）をどう替えるか。記録が届けばそれに替え、届かずに止めた・失敗したなら前回の記録を
 * 今回の結果として見せない。始めなかった知らせ（記録なし）では変えない（undefined）。停止の後の対象ごとの結果は、
 * 次に開いたときの判定の last が運ぶ。止めたのに完了の記録が届いたときも、止めた方を示す（#260）。
 */
function lastPatrolOf(startedAt: number, result: DobermanPatrolAllResult | undefined, stopped: boolean, stopRecorded: boolean | 'error', error: string | undefined): DobermanLastPatrol | undefined {
  if (result?.run && !(stopped && result.run.outcome === "done")) return { run: result.run }
  if (stopped) return { ended: { startedAt, status: "stopped", recorded: stopRecorded } }
  if (!result) return { ended: { startedAt, status: "failed", error: error ?? "closed_without_result" } }
}

/**
 * 案件を開き直したときの本体の結果（#260）。記録なしで終わった本体は、台帳の記録がそれより前の実行のものなら残す（前回の成功を
 * 今回の結果として見せない）。停止を台帳に記録できたときと、記録がその本体以降に始まった実行（別の画面・CLI を含む）の
 * ものなら替える。記録の時刻は秒まで。
 */
function arrivedPatrolOf(ended: DobermanLastPatrol["ended"], last: DobermanPatrolRun | null): DobermanLastPatrol {
  const covered = !ended || (ended.status === "stopped" && ended.recorded === true) || (!!last?.started_at && Date.parse(last.started_at) >= Math.floor(ended.startedAt / 1000) * 1000)
  return covered ? { run: last } : { ended }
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
