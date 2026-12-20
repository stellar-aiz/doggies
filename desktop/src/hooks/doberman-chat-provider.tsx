import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import {
  deleteDobermanChat, runDobermanAutoPatrol,
  runDobermanChatTurns, runDobermanListChats, runDobermanContextStatus, runDobermanPatrolDue, runDobermanPatrolStopped,
  type DobermanConversation, type DobermanHistory, type DobermanSavedTurn, type DobermanPatrolAllResult, type DobermanPatrolRun,
  type DobermanContextCheck, type DobermanProposalLedger,
} from "@/lib/doberman"
import { closeDobermanChat, forgetDobermanChat, jobRunning, listDobermanJobs, mergeSnapshot, newKey, sendDobermanPrompt, startDobermanChat, stopDobermanTurn, type DobermanJob } from "@/lib/doberman-jobs"
import { useOptionalWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { useDobermanView } from "@/hooks/use-doberman-view"
import { appendAppLog } from "@/lib/app-log"
import { REPO_ROOT } from "@/lib/repoRoot"
import { DobermanChatContext, pendingRequests, savedBodyReady, type DobermanChatContextType, type DobermanLastPatrol, type DobermanManualRejection, type DobermanManualStart, type DobermanTidyEnd, type DobermanTidyStatus, type DobermanSavedTurnsEntry, type HistoryRefreshReason } from "@/hooks/useDobermanChat"

type SavedTurnsState = { stamp: string; loading: boolean; turns?: DobermanSavedTurn[]; complete?: boolean; error?: string }

type HistoryEntry = { loading: boolean; data?: DobermanHistory; error?: string }
/** 裏で生成中の整理の会話（#3735）の鍵。最初のターンが終わるまで持つ。案件ごとに 1 本（#257）。 */
type Generating = { tidy?: string }
/**
 * 案件ごとの 1 回の整備（#257）。自動は到達時の時期の問い合わせから始まり、今回の本体（フォルダの整備と、議事録で確定した
 * 事実のキーコンテクストへの自動反映、Issue #312）・問い合わせに載った判定が裏で起動した整理の会話がすべて終わるまで続く。
 * 手動は「今すぐ整備する」から始まり、本体だけを持つ（Issue #315）。重複の防止・完了・停止はこれだけを見る。
 * pending は終わっていない処理（`due` 問い合わせ・`body` 本体・`chat:<鍵>` 生成）とその止め方（止める手段が
 * 無い処理は持たない）、tasks は今回始めた問い合わせ以外の処理の全部、failed は失敗で終わった処理。返事待ち・返信後の整理・
 * 通常の会話は含めない。
 */
type PatrolRun = {
  projectDir: string; manual: boolean; startedAt: number; stopRequested: boolean
  pending: Map<string, (() => void) | undefined>; tasks: Set<string>; failed: Set<string>
}
/** 問い合わせ以外の処理を始めたか。始めていなければ画面には出さず、手動を断る理由は checking になる。 */
const working = (run: PatrolRun) => run.tasks.size > 0
function registerRun(runs: Record<string, PatrolRun>, projectDir: string, manual: boolean): PatrolRun {
  const run: PatrolRun = { projectDir, manual, startedAt: Date.now(), stopRequested: false, pending: new Map(), tasks: new Set(), failed: new Set() }
  runs[projectDir] = run
  return run
}
/** 整理案の、作成の最後の答え（作成中かは generating、返事待ちかは台帳が持つ）。 */
type Checks = { tidy?: DobermanTidyEnd }

function tidyStatusOf(check: DobermanTidyEnd | undefined, tidyChat: string | undefined, ledger: DobermanProposalLedger | undefined): DobermanTidyStatus | undefined {
  if (tidyChat) return { status: 'checking' }
  const waiting = ledger?.waiting.find(row => row.kind === 'tidy')
  if (waiting) return { status: 'proposed', chatKey: waiting.chat_key, consent: waiting.consent }
  if (check) return { status: check }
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
  const { keyContexts, ledgers, latest, readStarted, readFinished, checkStarted, checkFinished } = useDobermanView()
  const [checks, setChecks] = useState<Record<string, Checks>>({})
  /** 整理の答えを替える。undefined は、判定し直せて前の終わり方が要らなくなったこと。 */
  const setCheck = useCallback((dir: string, check: Checks) => setChecks(prev => ({ ...prev, [dir]: { ...prev[dir], ...check } })), [])
  // 生成中の会話の正本。起動の前に同期で読み書きし、同じ案件で重ねない。state は描画用の写しで、書くのは putGenerating だけ。
  const [generating, setGenerating] = useState<Record<string, Generating>>({})
  const generatingRef = useRef(generating)
  /** add なら chatKey を登録する。そうでなければ chatKey が今の生成中のときだけ外して true を返す。 */
  const putGenerating = useCallback((projectDir: string, chatKey: string, add: boolean) => {
    const current = generatingRef.current[projectDir] ?? {}
    if (!add && current.tidy !== chatKey) return false
    generatingRef.current = { ...generatingRef.current, [projectDir]: add ? { tidy: chatKey } : {} }
    setGenerating(generatingRef.current)
    return true
  }, [])
  const statusDirs = useMemo(() => [...new Set([...Object.keys(checks), ...Object.keys(generating), ...Object.keys(ledgers)])], [checks, generating, ledgers])
  const tidyStatus = useMemo<DobermanChatContextType["tidyStatus"]>(() =>
    Object.fromEntries(statusDirs.map(dir => [dir, tidyStatusOf(checks[dir]?.tidy, generating[dir]?.tidy, ledgers[dir])])), [statusDirs, checks, generating, ledgers])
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
  // 整備欄の読み取り（`doberman context-proposal --status`、#237）。資料を数えないので重ねて起動してよく、単一化も終了後の予約も持たない。
  // 応答を採るかは useDobermanView が決め、ここは起動と記録だけを持つ。
  const refreshContextStatus = useCallback((projectDir: string) => {
    const gen = readStarted(projectDir)
    const log = projectLog("doberman-context-status", projectDir)
    const startedAt = performance.now()
    const elapsed = () => Math.round(performance.now() - startedAt)
    log(`started gen=${gen}`)
    runDobermanContextStatus({ repoRoot: REPO_ROOT, projectDir }).then(status => {
      if (readFinished(projectDir, gen, status)) log(`completed gen=${gen} duration_ms=${elapsed()}`)
      else log(`stale gen=${gen} latest=${latest(projectDir)} duration_ms=${elapsed()}`)
    }).catch((error: unknown) => {
      // 前回の読み取りの結果は消さない（字数と返事待ちを保つ）。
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
  const release = useCallback((run: PatrolRun, task: string, failed = false) => {
    if (!run.pending.delete(task)) return
    if (failed) run.failed.add(task)
    if (run.pending.size > 0) return
    if (patrolRuns.current[run.projectDir] === run) delete patrolRuns.current[run.projectDir]
    viewRun(run.projectDir)
    const outcome = run.stopRequested ? "stopped" : run.failed.size > 0 ? "failed" : working(run) ? "done" : "idle"
    autoPatrolLog(run.projectDir)(`run_finished trigger=${run.manual ? "manual" : "auto"} outcome=${outcome} tasks=${[...run.tasks].join(",") || "-"}${run.failed.size ? ` failed=${[...run.failed].join(",")}` : ""}`)
  }, [viewRun])
  /**
   * 整備の本体を起動する。manual は「今すぐ整備する」（#226。`--all`）、それ以外は到達時の自動整備（`--auto`。フォルダの
   * 整備の後に、議事録で確定した事実をキーコンテクストへ反映する。Issue #312）。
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
      // 整備で目次ができる・変わり、自動反映で基本文脈の字数も変わるので読み直す（問題は終了の知らせの記録が運ぶ、#237）。
      refreshContextStatus(projectDir)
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
  }, [hold, release, refreshContextStatus, putLastPatrol])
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
  const endRunChat = useCallback((projectDir: string, chatKey: string, failed: boolean) => {
    const run = patrolRuns.current[projectDir]
    if (run) release(run, `chat:${chatKey}`, failed)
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
      if (turn && !jobRunning(job) && putGenerating(job.projectDir, job.chatKey, false)) {
        // 最初のターンが終わった。出し終えたかは CLI の台帳が正で、下の読み直し（--status）で行に載る
        const stopped = turn.status === 'stopped' || stoppingChat(job.projectDir, job.chatKey)
        setCheck(job.projectDir, { tidy: stopped ? 'stopped' : turn.status === 'completed' ? undefined : 'failed' })
        endRunChat(job.projectDir, job.chatKey, turn.status !== 'completed')
      }
      // 閉じた会話の保存済みのターンを、一覧の行（ターン数と最後のターン）へ反映する。行の印が変わるので、次にその会話を
      // 選んだときに本文だけを読み直す。Rust が job を手放した後の再開でも、再開後に足したターンが消えない（#189）。
      if (old && old.connection !== 'closed' && job.connection === 'closed') advanceHistoryRow(job)
      if (old !== job && turn && !jobRunning(job) &&
          (old?.turns.at(-1)?.turnKey !== turn.turnKey || (old && jobRunning(old)))) {
        // 履歴は開いた時点のまま保ち、読み直さない。終わった会話は job から表示する（#180）。返事待ちの行は台帳が正なので
        // 整備欄を読み直す（#237。整理案への返事で返事待ちが解けるのも、会話で基本文脈を書き換えた後の字数もここで出る）。
        refreshContextStatus(job.projectDir)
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
  }, [refreshContextStatus, setCheck, putGenerating, stoppingChat, endRunChat, advanceHistoryRow])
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
  const send = useCallback((projectDir: string, key: string, text: string, reviewMinutes = false, preserveDraft = false, onSent?: () => void) => perform(projectDir, key, async () => {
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
      // 別の端末・作成元不明の会話へは送らない。分岐は「この会話から新しく始める」で明示的に行う（Issue #383）。
      if (saved?.fork_reason) throw new Error('この会話はここからは続けられません。この会話から新しく始めてください。')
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
      sent = await sendDobermanPrompt(job, text, reviewMinutes, turnKey)
      if (!reviewMinutes && !preserveDraft) { setDraft(key, ''); onSent?.() }
    } finally { sending.current.delete(turnKey) }
    // 未送信で先に終わっていれば、取り込み済みの新しい job から空けた入力欄へ一度だけ戻る
    accept([sent])
    if (cancelled.current.has(key)) await stopDobermanTurn(sent)
  }), [perform, accept, setDraft])
  // 開いたときに裏で起動する整理の会話。最初のターンを送り、送った後に止められていたら止める。
  const launchBackground = useCallback((projectDir: string, chatKey: string, sendFirst: (job: DobermanJob) => Promise<DobermanJob>) =>
    perform(projectDir, chatKey, async () => {
      // 起動できなかった割り当ては、次の判定が同じ鍵で答え直す（Issue #315）。開いたことのある鍵は記録の backend で開く
      const backend = jobsRef.current[chatKey]?.backend ?? historiesRef.current[projectDir]?.data?.conversations.find(c => c.id === chatKey)?.backend
      const job = await startDobermanChat(projectDir, chatKey, false, REPO_ROOT, backend)
      accept([job])
      if (cancelled.current.has(chatKey)) throw new Error('cancelled before sending')
      const sent = await sendFirst(job)
      accept([sent])
      if (cancelled.current.has(chatKey)) await stopDobermanTurn(sent)
    }), [perform, accept])
  /**
   * 割り当てられた整理の会話を裏で起動する。同じ案件で生成中なら起動しない（重ねない・予約しない）。
   * その整備の処理として最初のターンの終わりまで追い、止められた整備では起動しない（#257）。
   */
  const launchTidy = useCallback((projectDir: string, chatKey: string, sendFirst: (job: DobermanJob) => Promise<DobermanJob>, run: PatrolRun) => {
    const log = autoPatrolLog(projectDir)
    if (generatingRef.current[projectDir]?.tidy) { log(`context_tidy_start skipped=running chat=${chatKey}`); return }
    if (run.stopRequested) {
      setCheck(projectDir, { tidy: 'stopped' })
      log(`context_tidy_start skipped=stopped chat=${chatKey}`)
      return
    }
    putGenerating(projectDir, chatKey, true)
    // 生成中の会話は止め、起動中の会話は送る前後で止めさせる（launchBackground が cancelled を見る）。
    hold(run, `chat:${chatKey}`, () => {
      cancelled.current.add(chatKey)
      const job = jobsRef.current[chatKey]
      if (job && jobRunning(job)) stopDobermanTurn(job).catch(error => log(`stop_chat_failed chat=${chatKey} detail=${errorText(error)}`))
    })
    void launchBackground(projectDir, chatKey, sendFirst).then(launched => {
      if (launched) return
      log(`context_tidy_start_failed chat=${chatKey}`)
      if (!putGenerating(projectDir, chatKey, false)) return // ターンの終わりとして処理済み
      setCheck(projectDir, { tidy: stoppingChat(projectDir, chatKey) ? 'stopped' : 'failed' })
      endRunChat(projectDir, chatKey, true)
    })
  }, [putGenerating, hold, launchBackground, setCheck, stoppingChat, endRunChat])
  // キーコンテクストの判定の答え（`patrol --due` の context）を反映し、割り当てた整理の会話を裏で起動する（#249）。
  // 議事録で確定した事実の反映は会話にせず、自動整備の本体が行う（Issue #312。起動は arrive が決める）。判定の後の
  // 読み直しは呼び出し元が 1 回だけ行う（#237）。起動できなかった会話は CLI の台帳に「始まっていない」と残り、次の到達で
  // 判定し直される。判定が失敗を答えたら true を返す。
  const applyContext = useCallback((projectPath: string, context: DobermanContextCheck, startGen: number | undefined, run: PatrolRun) => {
    autoPatrolLog(projectPath)(`context status=${context.status}${context.reason ? ` reason=${context.reason}` : ""}`)
    if (context.status === 'failed') return true
    // 判定し直せたので、整理案の前の終わり方を替える（本体の結果には触れない、#260）。
    setCheck(projectPath, { tidy: undefined })
    // 判定の間に整備欄の読み取りがあれば、台帳と字数は採らない（useDobermanView が決める、#237）。整理の会話の開始は、
    // 古くても続ける。
    checkFinished(projectPath, startGen, { waiting: context.waiting ?? [] }, context.key_context)
    const tidy = context.tidy_start
    // 文字数上限を超えた版の整理の提案（#3735）。裏で起動し、最初のターンは CLI が読むだけにする
    if (tidy) launchTidy(projectPath, tidy.chat_key, job => sendDobermanPrompt(job, tidy.text), run)
    return false
  }, [launchTidy, setCheck, checkFinished])
  /**
   * 「今すぐ整備する」（#226）。時期・件数・自動整備の設定を問わず全対象を整備する。キーコンテクストは判定も反映もしない
   * （Issue #312。自動反映は到達時の自動整備だけが行う）。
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
   * （手動も受け付けない、#257）。フォルダの整備の時期か、キーコンテクストの自動反映が要る（context.status が due、
   * Issue #312）なら本体を起動し、答えに判定（context）が載っていれば反映して整理の会話を起動する。
   * 載せるか（60 分・自動整備の設定・当日停止・処理中）は CLI だけが決める（#249）。返す Promise は答え（または失敗）を
   * 反映し終えたら解決し、失敗しない。
   */
  const arrive = useCallback((projectDir: string): Promise<void> => {
    const log = autoPatrolLog(projectDir)
    if (patrolRuns.current[projectDir]) { log("arrived skipped=busy"); return Promise.resolve() }
    log("arrived")
    const run = registerRun(patrolRuns.current, projectDir, false)
    run.pending.set("due", undefined) // 止める手段は無い。問い合わせだけの間は画面に出さない（tasks に入れない）
    putLastPatrol(projectDir, prev => ({ run: prev?.run, ended: prev?.ended, checking: true }))
    const startGen = checkStarted(projectDir)
    return runDobermanPatrolDue({ repoRoot: REPO_ROOT, projectDir }).then(({ due, reason, checkId, last, context }) => {
      log(`due due=${due} reason=${reason} check_id=${checkId ?? "-"} last=${last?.run_id ?? "none"} context=${context?.status ?? "-"}`)
      // 前回の一括整備の記録（#235）。
      putLastPatrol(projectDir, prev => ({ ...arrivedPatrolOf(prev?.ended, last), ...(reason === "running" && { external: true }) }))
      // 判定から起こす自動整備へ同じ確認の識別子を渡す。正常に終えたかの判定は CLI が持つ（#238）。止められていたら起動しない
      const start = due || context?.status === "due"
      if (start && run.stopRequested) log("due skipped=stopped")
      else if (start) startBody(run, checkId)
      release(run, "due", context ? applyContext(projectDir, context, startGen, run) : false)
    }, (error: unknown) => {
      const detail = errorText(error)
      log(`due_failed detail=${detail}`)
      // 問い合わせの失敗。知っている記録は残し、取得できなかったことを添える（#235）。
      putLastPatrol(projectDir, prev => ({ run: prev?.run, ended: prev?.ended, failed: detail }))
      release(run, "due", true)
    })
  }, [release, startBody, putLastPatrol, applyContext, checkStarted])
  // 案件に着いたとき。時期の問い合わせ（キーコンテクストの判定を含む、#249）の後に、整備欄の読み取りを 1 回だけ行う（#237。表示の
  // ために資料を数えない）。判定を省いた到達でも、返事待ちと字数はこの読み取りで出る。
  const onArrival = useCallback((projectPath: string) => {
    void arrive(projectPath).then(() => refreshContextStatus(projectPath))
  }, [arrive, refreshContextStatus])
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
    // 返事待ちの整理の会話を消したら、台帳の答えに替える（#237）。
    if (pendingRequests(tidyStatus[projectDir]).some(request => request.chatKey === key)) refreshContextStatus(projectDir)
  }), [perform, tidyStatus, refreshContextStatus])
  // 表示する履歴は、開いた時点の一覧から削除した会話を除いたもの。削除の前に始まった読み取りが後から届いても戻らない（#180）。
  const visibleHistories = useMemo(() => deletedKeys.size === 0 ? histories : Object.fromEntries(Object.entries(histories).map(([dir, entry]) =>
    [dir, entry.data ? { ...entry, data: { ...entry.data, conversations: entry.data.conversations.filter(c => !deletedKeys.has(c.id)) } } : entry])), [histories, deletedKeys])
  const value = { jobs, selected, drafts, errors, pending, histories: visibleHistories, savedTurnsOf, loadSavedTurns, keyContexts, tidyStatus, generating, refreshHistory, refreshContextStatus, select, newChat, setDraft, send, cancelPending, cancel, remove, autoPatrols, stopAutoPatrol, startManualPatrol, lastPatrols }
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
