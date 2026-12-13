import { jobRunning } from "@/lib/doberman-jobs"
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { useListenSession } from "@/hooks/useListenSession"
import { useMinutesJob, type MinutesJobTarget } from "@/hooks/useMinutesJob"
import { usePostMeetingExtras } from "@/hooks/usePostMeetingExtras"
import { useDobermanChat, type DobermanChatContextType } from "@/hooks/useDobermanChat"
import { useMinutesCorrectChat } from "@/hooks/useMinutesCorrectChat"
import { useHuskyMentions } from "@/hooks/useHuskyMentions"
import { useProjects } from "@/hooks/useProjects"
import { AgentRunsContext, type AgentRun, type AgentRunActivity, type AgentRunInput, type AgentRunTarget, type AgentRunsContextType } from "@/hooks/useAgentRuns"
import type { DobermanSniffTarget } from "@/lib/doberman"
import { basename, minutesRelPathIn } from "@/lib/utils"
import { sendCompletionNotification, useCompletionNotifications } from "@/hooks/useCompletionNotifications"

// 「どの犬がどのプロジェクトで走っているか」の唯一の観測点（#1395）。左ペインの Agent 一覧は
// この provider だけを読み、犬ごとの分岐を持たない（消費側に犬を足させない）。
//
// 供給元は 2 種類あり、消費側はどちらかを知らない:
// - 導出: 既に App 直下にある useListenSession（#1212 / #1274）・
//   useMinutesJob（#1655）・useDobermanChat（#1947）・useMinutesCorrectChat（#1999）から
//   写像する。状態を二重に持たない。
// - 登録: ローカル state のまま残る実行（ハスキー / パグの thinking）が
//   useRegisterAgentRuns で事実だけを publish する。
//
// 将来この 2 種類の内訳が変わっても（例: 実行そのものを provider へ移管）、消費側は無改造で済む。
//
// #1400 でここに「終了台帳」が加わった。登録側は「走っている事実」だけを publish する
// （#1395 の規約）ので、ターンの終了は live 集合から run が消えたことでしか観測できない。
// それを見られるのは差分を取れるこの provider だけなので、終了の保持責務もここに置く。

/** 終了台帳の上限。ユーザーが一度もクリックしなくても一覧が無限に伸びないようにする。 */
const MAX_FINISHED = 20

/** 終了台帳に積む run（live から消えた瞬間の最終スナップショット + 終了時刻）。 */
type FinishedRun = AgentRunInput & { finishedAt: number }

type Ledger = {
  /** 直前に観測した live 集合（id → 最終スナップショット）。終了の差分を取るために保持する。 */
  live: Record<string, AgentRunInput>
  /** 終了した run（新しい順、最大 MAX_FINISHED 件）。クリック（dismiss）で外れる。 */
  finished: FinishedRun[]
}

const EMPTY_LEDGER: Ledger = { live: {}, finished: [] }

/** 整備の実行を持たない Doberman の context（会話だけを差し替えたテスト等）の受け皿。 */
const NO_PATROLS: DobermanChatContextType["patrols"] = {}
const NO_AUTO_PATROLS: DobermanChatContextType["autoPatrols"] = {}

/** 議事録化ジョブの種類ごとの作業の事実。 */
const MINUTES_JOB_ACTIVITY: Record<MinutesJobTarget["kind"], AgentRunActivity> = {
  import: "importing-minutes", regenerate: "regenerating-minutes", chat: "making-chat-minutes",
}

/** 整備の対象ごとの作業の事実。対象を足したら型がここへの追加を求める。 */
const PATROL_ACTIVITY: Record<DobermanSniffTarget, AgentRunActivity> = { minutes: "tidying-minutes", work: "tidying-work", data: "tidying-data" }

/** live 集合が実質変わったか。detail の変化も終了行のツールチップに出るため署名に含める。 */
const signature = (runs: Record<string, AgentRunInput>) =>
  Object.keys(runs)
    .sort()
    .map((id) => JSON.stringify(runs[id]))
    .join(" ")

/**
 * 直前の live 集合と現在の live 集合を突き合わせ、消えた run を終了台帳へ移す。
 * live に再登場した id は台帳から外す（live 先勝ち。同一セッションの 2 ターン目や
 * StrictMode の retract → publish 往復でも重複行にならない）。
 *
 * 台帳は常に新しい順で持つので、上限超過は末尾（台帳に入るのが最も古い run）から落ちる。
 * 複数 run が同じ描画で消えた場合の新旧は、live へ載った順（＝ live の挿入順）で決める。
 */
function reconcile(prev: Ledger, live: Record<string, AgentRunInput>, completedTargets: Map<string, AgentRunTarget>): Ledger {
  // 終了時刻はここで打つ（描画本体を純粋に保つため、時刻取得はコンポーネント外に置く）。
  const now = Date.now()
  const vanished = Object.values(prev.live)
    .filter((run) => !(run.id in live))
    .map((run): FinishedRun => ({ ...run, target: completedTargets.get(run.id) ?? run.target, finishedAt: now }))
    .reverse()
  const finished = [...vanished, ...prev.finished.filter((run) => !(run.id in live))]
  return { live, finished: finished.slice(0, MAX_FINISHED) }
}

export function AgentRunsProvider({ children }: { children: ReactNode }) {
  // 登録元（useId）→ その登録元が今抱えている run 集合。
  const [sources, setSources] = useState<Record<string, AgentRunInput[]>>({})
  const [ledger, setLedger] = useState<Ledger>(EMPTY_LEDGER)
  const { sessions } = useListenSession()
  const { jobs: minutesJobs } = useMinutesJob()
  const { extras: meetingExtras } = usePostMeetingExtras()
  const { jobs: dobermanChats, patrols: dobermanPatrols = NO_PATROLS, autoPatrols: dobermanAutoPatrols = NO_AUTO_PATROLS } = useDobermanChat()
  const { chats: correctChats } = useMinutesCorrectChat()
  const huskyMentions = useHuskyMentions()?.projects
  const { projects } = useProjects()
  const { enabled: notificationsEnabled } = useCompletionNotifications()
  const observedFinishes = useRef(new WeakSet<FinishedRun>())
  const latest = useRef({ live: EMPTY_LEDGER.live, finished: EMPTY_LEDGER.finished, enabled: false, nameOf: (path: string) => basename(path) })
  const mounted = useRef(false)

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const publish = useCallback((source: string, runs: AgentRunInput[]) => {
    setSources((prev) => ({ ...prev, [source]: runs }))
  }, [])

  const retract = useCallback((source: string) => {
    setSources((prev) => {
      if (!(source in prev)) return prev
      const next = { ...prev }
      delete next[source]
      return next
    })
  }, [])

  // ユーザーが終了行の「終了」ボタンを押したら台帳から外す（＝「確認した」の意思表示。
  // 行クリックは遷移だけで、見に行っても消えない。#1400 / #1634）。
  const dismiss = useCallback((id: string) => {
    setLedger((prev) => {
      const finished = prev.finished.filter((run) => run.id !== id)
      return finished.length === prev.finished.length ? prev : { ...prev, finished }
    })
  }, [])

  // 表示名はレジストリを正とし、登録側には持たせない（4 箇所で projects を引かせないため）。
  // レジストリに無いパス（削除直後等）はフォルダ名へフォールバックする。
  const nameOf = useCallback(
    (projectPath: string) => projects.find((p) => p.path === projectPath)?.name ?? basename(projectPath),
    [projects]
  )

  // 会議セッション（#1212 / #1274）・議事録化（#1655）・文脈メンテ（#1947）を run へ写す。
  //
  // 会議は 1 セッション = 1 run に畳む（#1400）。live / post を別 id にすると、聞き取りを
  // 止めた瞬間に「終了した listen 行」と「議事録生成中の post 行」が並び、まだ終わっていない
  // 作業に終了表示が付く。停止要求中（stopRequested）も live のままにして、議事録が出る
  // （または失敗する）まで 1 行が生き続けるようにする。
  const { derived, completedTargets } = useMemo(() => {
    const out: AgentRunInput[] = []
    const completedTargets = new Map<string, AgentRunTarget>()
    for (const s of Object.values(sessions)) {
      const id = `${s.projectDir}::meeting::${s.id}`
      if (s.minutes) {
        const minutesRelPath = minutesRelPathIn(s.projectDir, s.minutes.path)
        if (minutesRelPath) completedTargets.set(id, { kind: "meeting", meetingId: s.id, minutesRelPath })
        continue
      }
      if (s.errorMsg != null) continue
      const post = s.phase === "post"
      out.push({
        id,
        projectPath: s.projectDir,
        agent: "meeting",
        ...(post && { target: { kind: "meeting", meetingId: s.id } }),
        activity: post ? "generating-minutes" : s.stopRequested ? "stopping" : "listening",
        startedAt: s.startedAt ?? 0,
      })
    }
    // 議事録化（#1655）。失敗して未確認のまま残っているジョブは「走っている」ではないので出さない
    // （読むのはシェパードペインの取り込み / 未議事録ビュー）。
    for (const [projectPath, job] of Object.entries(minutesJobs)) {
      if (job.status !== "running") continue
      out.push({
        id: `${projectPath}::meeting::${job.target.kind}`,
        projectPath,
        agent: "meeting",
        activity: MINUTES_JOB_ACTIVITY[job.target.kind],
        startedAt: job.startedAt,
      })
    }
    // メンションの下書き作り（ハスキー、#177）。何も無い見回りは載せない。
    for (const [projectPath, { answeringSince }] of Object.entries(huskyMentions ?? {})) {
      if (answeringSince === null) continue
      out.push({ id: `${projectPath}::work::mentions`, projectPath, agent: "work", activity: "drafting-replies", startedAt: answeringSince })
    }
    // 会議後の成果物（PDF 版・図解、#2544）。議事録のあとに別のプロセスで作るので、議事録とは別の行。
    for (const [projectPath, extra] of Object.entries(meetingExtras)) {
      if (extra.phase !== "running") continue
      out.push({
        id: `${projectPath}::meeting::extras`,
        projectPath,
        agent: "meeting",
        activity: "creating-meeting-extras",
        startedAt: extra.startedAt,
      })
    }
    // 文脈メンテ（ドーベルマン、#1947。旧 #1872）。別タブ・別プロジェクトへ切り替えても実行は
    // 生きているので、稼働行も生き続ける（閉じた瞬間に〈終了〉へ落ちるのが #1659 のバグだった）。
    // 会話ごとの行から実行元の会話へ戻れるよう、chatKey を遷移先にする。
    for (const chat of Object.values(dobermanChats)) {
      if (!jobRunning(chat)) continue
      const projectPath = chat.projectDir
      out.push({
        id: chat.jobId,
        projectPath,
        agent: "plan",
        target: { kind: "thread", chatId: chat.chatKey },
        // 会話の題名（#1963）が届いていればそれを、届く前・生成失敗時は固定表記に degrade。
        detail: chat.title ?? undefined,
        activity: "maintaining-context",
        startedAt: chat.turns.at(-1)?.startedAt ?? 0,
      })
    }
    // 整備（ドーベルマン `patrol`、#3208）。停止を待っている間も走っている。
    // 整備の様子と停止の操作はホームの「整備」の欄にしかないので、遷移先はホーム（#3435）。
    for (const [projectPath, byTarget] of Object.entries(dobermanPatrols)) {
      for (const target of Object.keys(byTarget) as DobermanSniffTarget[]) {
        const patrol = byTarget[target]
        if (patrol?.status !== "running" && patrol?.status !== "stopping") continue
        out.push({
          id: `${projectPath}::plan::patrol-${target}`,
          projectPath,
          agent: "plan",
          target: { kind: "home" },
          activity: PATROL_ACTIVITY[target],
          startedAt: patrol.startedAt,
        })
      }
    }
    // 自動整備（ドーベルマン `patrol --all`、#3489）。止めるのも手動の整備と同じくホームの「整備」の欄から。
    for (const [projectPath, autoPatrol] of Object.entries(dobermanAutoPatrols)) {
      out.push({
        id: `${projectPath}::plan::auto-patrol`,
        projectPath,
        agent: "plan",
        target: { kind: "home" },
        activity: "tidying-all",
        startedAt: autoPatrol.startedAt,
      })
    }
    // 議事録メンテ（シェパード correct、#1999）。#1999 以前はチャット component が
    // useRegisterAgentRuns で publish していたが、寿命が provider へ移ったので導出へ変えた
    // （議事録ビューを閉じても実行は生きているので、稼働行も生き続ける）。
    // 作業行は会話の chatKey を渡し、表示側が現在の議事録パスを解決する（#2820）。
    for (const [id, chat] of Object.entries(correctChats)) {
      if (!chat.thinking) continue
      // 会話 ID は `{projectDir}::{chatKey}`（useMinutesCorrectChat.conversationId）。
      // プロジェクトパスは先頭要素で、chatKey は `1_Communication/Minutes/...` なので `::` を含まない。
      const projectPath = id.slice(0, id.lastIndexOf("::"))
      out.push({
        id: `${id}::meeting::correct`,
        projectPath,
        agent: "meeting",
        target: { kind: "minutes-correction", chatKey: id.slice(projectPath.length + 2) },
        // 会話の題名（#1963）が届いていればそれを、届く前は固定表記に degrade。
        detail: chat.title,
        activity: "correcting-minutes",
        startedAt: chat.turnStartedAt ?? 0,
      })
    }
    return { derived: out, completedTargets }
  }, [sessions, minutesJobs, meetingExtras, dobermanChats, dobermanPatrols, dobermanAutoPatrols, correctChats, huskyMentions])

  // 導出 + 登録をマージした「いま走っている集合」。id 衝突（同じ実行を 2 系統から拾う等）は
  // 先勝ちで畳み、一覧に同じ行が二重に出ないようにする。
  const live = useMemo(() => {
    const byId: Record<string, AgentRunInput> = {}
    for (const run of [...derived, ...Object.values(sources).flat()]) {
      if (run.id in byId) continue
      byId[run.id] = run
    }
    return byId
  }, [derived, sources])

  // 終了は「live から消えた」ことで観測する。effect ではなく描画時の state 調整パターンで
  // 畳み、react-hooks/set-state-in-effect（このコードベースが一貫して避けているパターン）を
  // 新たに持ち込まない。台帳が持つ
  // 直前の live と一致したら止まるので収束する。
  if (signature(live) !== signature(ledger.live)) {
    setLedger((prev) => reconcile(prev, live, completedTargets))
  }

  useEffect(() => {
    latest.current = { live, finished: ledger.finished, enabled: notificationsEnabled, nameOf }
  }, [live, ledger.finished, notificationsEnabled, nameOf])

  useEffect(() => {
    for (const finished of ledger.finished) {
      if (observedFinishes.current.has(finished)) continue
      observedFinishes.current.add(finished)
      if (!notificationsEnabled) continue
      // A retract/publish pair can temporarily remove a live run. Check after the
      // next task, and only send if that exact finish still exists and is not live.
      setTimeout(() => {
        const current = latest.current
        if (!mounted.current || !current.enabled || finished.id in current.live ||
            !current.finished.includes(finished)) return
        void sendCompletionNotification({ ...finished, projectName: current.nameOf(finished.projectPath), status: "finished" })
      }, 0)
    }
  }, [ledger.finished, notificationsEnabled])

  // 稼働中（開始の古い順）→ 終了（終了の新しい順）。台帳は reconcile でも live 先勝ちに
  // 畳んでいるが、調整が commit される前の描画で二重行を出さないよう、ここでも live を除く。
  const runs = useMemo(() => {
    const running = Object.values(live)
      .map((run): AgentRun => ({ ...run, projectName: nameOf(run.projectPath), status: "running" }))
      .sort((a, b) => a.startedAt - b.startedAt)
    // 台帳は常に新しい順で持っているので並べ替えは不要。
    const finished = ledger.finished
      .filter((run) => !(run.id in live))
      .map((run): AgentRun => ({ ...run, projectName: nameOf(run.projectPath), status: "finished" }))
    return [...running, ...finished]
  }, [live, ledger, nameOf])

  const value = useMemo<AgentRunsContextType>(
    () => ({ runs, publish, retract, dismiss }),
    [runs, publish, retract, dismiss]
  )

  return <AgentRunsContext.Provider value={value}>{children}</AgentRunsContext.Provider>
}
