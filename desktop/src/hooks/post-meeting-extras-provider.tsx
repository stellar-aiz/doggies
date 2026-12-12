import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"

import { useListenSession } from "@/hooks/useListenSession"
import { useMinutesJob } from "@/hooks/useMinutesJob"
import {
  PostMeetingExtrasContext,
  type PostMeetingExtras,
  type PostMeetingExtrasContextType,
  type PostMeetingExtrasSource,
} from "@/hooks/usePostMeetingExtras"
import { recordAppDiagnostic, type AppDiagnostic } from "@/lib/app-log"
import type { DoggiesEnvelope } from "@/lib/doggies"
import { REPO_ROOT } from "@/lib/repoRoot"
import { listPostMeetingExtras, runPostMeetingExtras, type PostMeetingExtraStep, type ShepherdBackend } from "@/lib/shepherd"
import { minutesFileName } from "@/lib/utils"

// 会議後に作るもの（PDF 版・会議の図解）の選択と作成を projectDir 単位で持つ provider（#2544）。
//
// 選択は議事録の処理（会議 #1212 / 作り直し・取り込み #1655）が post_meeting_started を出した時点で
// 出し、議事録ができた時点（minutes_written）で決める。会議の子プロセスに desktop の回答を待たせない
// ため、作成は議事録の処理とは別のプロセス（shepherd post-meeting-extras）で起動する。
//
// 既定のままなら何もしなくてよい。議事録ができた時点で × で閉じていなければ、確定済みなら確定した
// 項目、未確定ならその時点でチェックしている項目を作る（2026-10-19 の決定）。× は中止で、何も作らない。
//
// 議事録の処理の状態は 2 つの provider から読むだけで、そちらへは書かない（どちらの provider も
// この機能を知らないままにする）。項目と初期値は CLI（--list）が正本で、ここでは持たない。

type Diagnostic = Omit<AppDiagnostic, "event">

function log(fields: Diagnostic) {
  recordAppDiagnostic({ event: "post_meeting_extras", ...fields })
}

/** 議事録の処理 1 本の観測結果。provider ごとの形の違いをここで畳む。 */
type MinutesSignal = {
  projectDir: string
  sessionTs: string
  source: PostMeetingExtrasSource
  backend?: ShepherdBackend
  /** 議事録ができていればそのプロジェクト相対パス、できなかったら null、まだなら undefined。 */
  minutesRel: string | null | undefined
}

function minutesRelOf(path: string | null | undefined): string | null {
  const name = path ? minutesFileName(path) : undefined
  return name ? `1_Communication/Minutes/${name}` : null
}

export function PostMeetingExtrasProvider({ children }: { children: ReactNode }) {
  const [extras, setExtras] = useState<Record<string, PostMeetingExtras>>({})
  const { sessions } = useListenSession()
  const { jobs, results } = useMinutesJob()
  // 実行ハンドル（projectDir → { seq, cancel }）。seq は遅れて届く旧プロセスのイベントを捨てる世代印。
  const runsRef = useRef<Record<string, { seq: number; cancel: () => void }>>({})
  const seqRef = useRef(0)
  // 項目の一覧（CLI の --list）。一度読めたら使い回す。読めなかったら次の選択で読み直す。
  const catalogRef = useRef<Promise<PostMeetingExtraStep[]> | null>(null)
  // 選択を出した / 決着させた議事録の処理（`${projectDir}::${sessionTs}`）。同じ処理で二度出さない。
  const openedRef = useRef(new Set<string>())
  const settledRef = useRef(new Set<string>())
  // effect から最新の state を読む（setState の updater の中で副作用を起こさないため）。
  const extrasRef = useRef(extras)
  useEffect(() => {
    extrasRef.current = extras
  }, [extras])

  const patch = useCallback((projectDir: string, sessionTs: string, next: (cur: PostMeetingExtras) => PostMeetingExtras | null) => {
    setExtras((prev) => {
      const cur = prev[projectDir]
      if (!cur || cur.sessionTs !== sessionTs) return prev
      const updated = next(cur)
      if (updated === cur) return prev
      const out = { ...prev }
      if (updated) out[projectDir] = updated
      else delete out[projectDir]
      return out
    })
  }, [])

  const loadCatalog = useCallback(() => {
    if (!catalogRef.current) {
      catalogRef.current = listPostMeetingExtras({ repoRoot: REPO_ROOT }).catch((error: unknown) => {
        catalogRef.current = null
        throw error
      })
    }
    return catalogRef.current
  }, [])

  const open = useCallback(
    ({ projectDir, sessionTs, source }: MinutesSignal) => {
      const key = `${projectDir}::${sessionTs}`
      if (openedRef.current.has(key)) return
      openedRef.current.add(key)
      // 前の会議の「作り終えた」表示は、次の会議の選択に置き換える（作成中は残す: busy で判定する）。
      setExtras((prev) => {
        const cur = prev[projectDir]
        if (cur && (cur.phase === "running" || cur.phase === "queued" || cur.phase === "selecting")) return prev
        return {
          ...prev,
          [projectDir]: { phase: "selecting", sessionTs, source, catalog: null, catalogFailed: false, checked: [], touched: false },
        }
      })
      log({ extras_action: "shown", extras_source: source })
      loadCatalog().then(
        (catalog) =>
          patch(projectDir, sessionTs, (cur) =>
            cur.phase === "selecting" && cur.catalog === null
              ? { ...cur, catalog, checked: catalog.filter((step) => step.defaultChecked).map((step) => step.name) }
              : cur
          ),
        () => patch(projectDir, sessionTs, (cur) => (cur.phase === "selecting" ? { ...cur, catalogFailed: true } : cur))
      )
    },
    [loadCatalog, patch]
  )

  const launch = useCallback(
    (projectDir: string, cur: { sessionTs: string; source: PostMeetingExtrasSource; catalog: PostMeetingExtraStep[] }, steps: string[], minutesRel: string, backend?: ShepherdBackend) => {
      const { sessionTs, source, catalog } = cur
      const seq = ++seqRef.current
      runsRef.current[projectDir] = { seq, cancel: () => {} }
      setExtras((prev) => ({
        ...prev,
        [projectDir]: {
          phase: "running",
          sessionTs,
          source,
          catalog,
          steps,
          progress: Object.fromEntries(steps.map((step) => [step, "pending" as const])),
          warnings: [],
          startedAt: Date.now(),
        },
      }))
      log({ extras_action: "launched", extras_source: source, extras_steps: steps })
      const live = () => runsRef.current[projectDir]?.seq === seq
      const update = (next: (cur: PostMeetingExtras & { phase: "running" | "finished" }) => PostMeetingExtras) =>
        patch(projectDir, sessionTs, (c) => (c.phase === "running" ? next(c) : c))
      const finish = (failedReason?: string) => {
        if (!live()) return
        delete runsRef.current[projectDir]
        update((c) => {
          // 結果が届かないまま終わった項目は失敗として見せる（作成中のまま固まらせない）。
          const unfinished = c.steps.filter((step) => c.progress[step] === "pending" || c.progress[step] === "running")
          const progress = { ...c.progress }
          for (const step of unfinished) progress[step] = "failed"
          const warnings = failedReason
            ? [...c.warnings, ...unfinished.map((step) => ({ step, error: failedReason }))]
            : c.warnings
          log({
            extras_action: "finished",
            extras_source: source,
            extras_steps: c.steps.filter((step) => progress[step] === "written"),
          })
          return { ...c, phase: "finished", progress, warnings }
        })
      }
      const onEvent = (envelope: DoggiesEnvelope) => {
        if (!live()) return
        if (envelope.event === "post_meeting_step_started") {
          const { step } = envelope.payload
          update((c) => ({ ...c, progress: { ...c.progress, [step]: "running" } }))
        } else if (envelope.event === "post_meeting_step_failed") {
          const { step, error } = envelope.payload
          update((c) => ({ ...c, progress: { ...c.progress, [step]: "failed" }, warnings: [...c.warnings, { step, error }] }))
        } else if (envelope.event === "post_meeting_extras_finished") {
          const { results: stepResults } = envelope.payload
          update((c) => ({ ...c, progress: { ...c.progress, ...stepResults } }))
        } else if (envelope.event === "post_meeting_extras_skipped") {
          const { message } = envelope.payload
          log({ extras_action: "skipped", extras_source: source, extras_reason: "cli_skipped" })
          update((c) => ({ ...c, warnings: [...c.warnings, ...c.steps.map((step) => ({ step, error: message }))] }))
        }
      }
      const run = runPostMeetingExtras({
        repoRoot: REPO_ROOT,
        projectDir,
        sessionTs,
        minutesRel,
        backend,
        steps,
        onEvent,
        onClose: () => finish("作成が完了する前に処理が終了しました"),
        onError: (error: unknown) => {
          log({ extras_action: "skipped", extras_source: source, extras_reason: "spawn_failed" })
          finish(error instanceof Error ? error.message : String(error))
        },
      })
      if (live()) runsRef.current[projectDir]!.cancel = run.cancel
    },
    [patch]
  )

  /** 議事録の結果で選択を決着させる。できていれば作成を起動し、できなかったら作らない。 */
  const settle = useCallback(
    ({ projectDir, sessionTs, minutesRel, backend }: MinutesSignal) => {
      const key = `${projectDir}::${sessionTs}`
      if (minutesRel === undefined || settledRef.current.has(key)) return
      const cur = extrasRef.current[projectDir]
      if (!cur || cur.sessionTs !== sessionTs || (cur.phase !== "selecting" && cur.phase !== "queued")) return
      settledRef.current.add(key)
      const { source } = cur
      const skip = (reason: "minutes_not_written" | "catalog_unavailable" | "busy") => {
        log({ extras_action: "skipped", extras_source: source, extras_reason: reason })
        patch(projectDir, sessionTs, () => ({ phase: "skipped", sessionTs, source, reason }))
      }
      if (minutesRel === null) return skip("minutes_not_written")
      const decision = cur.phase === "queued" ? "confirmed" : cur.touched ? "modified_unconfirmed" : "untouched"
      const catalog = cur.catalog
      if (catalog === null) return skip("catalog_unavailable")
      const steps = cur.phase === "queued" ? cur.steps : cur.checked
      log({ extras_action: "decided", extras_source: source, extras_decision: decision, extras_steps: steps })
      if (steps.length === 0) {
        log({ extras_action: "skipped", extras_source: source, extras_reason: "nothing_selected" })
        patch(projectDir, sessionTs, () => null)
        return
      }
      if (runsRef.current[projectDir]) return skip("busy")
      launch(projectDir, { sessionTs, source, catalog }, steps, minutesRel, backend)
    },
    [launch, patch]
  )

  // 議事録の処理を 1 つの形に畳む。会議（listen / join）と、作り直し・取り込みのジョブ。
  const signals = useMemo(() => {
    const out: MinutesSignal[] = []
    for (const s of Object.values(sessions)) {
      // 会議中にも session_ts は届く（#3474）。選択は会議後処理が始まってから出す。
      if (!s.sessionTs || s.phase === "live") continue
      const failed = s.errorMsg != null || s.phase === "failed"
      out.push({
        projectDir: s.projectDir,
        sessionTs: s.sessionTs,
        source: "meeting",
        backend: s.backend,
        minutesRel: s.minutes ? minutesRelOf(s.minutes.path) : failed ? null : undefined,
      })
    }
    for (const [projectDir, job] of Object.entries(jobs)) {
      if (!job.sessionTs || job.target.kind === "chat") continue // チャットは録音が無く、会議後の成果物を作らない
      out.push({
        projectDir,
        sessionTs: job.sessionTs,
        source: job.target.kind,
        minutesRel: job.status === "failed" ? null : undefined,
      })
    }
    for (const [projectDir, result] of Object.entries(results)) {
      if (!result.sessionTs || jobs[projectDir]?.sessionTs === result.sessionTs) continue
      // source は結果からは分からないが、決着は選択を出したときの source で記録する（settle）。
      out.push({ projectDir, sessionTs: result.sessionTs, source: "regenerate", minutesRel: result.minutes.relPath })
    }
    return out
  }, [sessions, jobs, results])

  useEffect(() => {
    for (const signal of signals) {
      // 選択を出すのは議事録の処理が進行中のときだけ（終わった結果から後追いで出さない）。
      if (signal.minutesRel === undefined) open(signal)
      settle(signal)
    }
    // 議事録の処理が結果を出さずに消えた（停止・スタンバイに戻った）選択は、作らずに閉じる。
    for (const [projectDir, cur] of Object.entries(extrasRef.current)) {
      if (cur.phase !== "selecting" && cur.phase !== "queued") continue
      if (signals.some((s) => s.projectDir === projectDir && s.sessionTs === cur.sessionTs)) continue
      settle({ projectDir, sessionTs: cur.sessionTs, source: cur.source, minutesRel: null })
    }
  }, [signals, open, settle])

  const toggle = useCallback((projectDir: string, step: string) => {
    setExtras((prev) => {
      const cur = prev[projectDir]
      if (!cur || cur.phase !== "selecting") return prev
      const checked = cur.checked.includes(step) ? cur.checked.filter((s) => s !== step) : [...cur.checked, step]
      return { ...prev, [projectDir]: { ...cur, checked, touched: true } }
    })
  }, [])

  const confirm = useCallback((projectDir: string) => {
    setExtras((prev) => {
      const cur = prev[projectDir]
      if (!cur || cur.phase !== "selecting" || cur.catalog === null) return prev
      return { ...prev, [projectDir]: { phase: "queued", sessionTs: cur.sessionTs, source: cur.source, catalog: cur.catalog, steps: cur.checked } }
    })
  }, [])

  const dismiss = useCallback((projectDir: string) => {
    const cur = extrasRef.current[projectDir]
    if (!cur || cur.phase === "running") return
    if (cur.phase === "selecting" || cur.phase === "queued") {
      settledRef.current.add(`${projectDir}::${cur.sessionTs}`)
      log({ extras_action: "decided", extras_source: cur.source, extras_decision: "dismissed", extras_steps: [] })
    }
    setExtras((prev) => {
      if (!(projectDir in prev) || prev[projectDir].phase === "running") return prev
      const next = { ...prev }
      delete next[projectDir]
      return next
    })
  }, [])

  const value = useMemo<PostMeetingExtrasContextType>(
    () => ({ extras, toggle, confirm, dismiss }),
    [extras, toggle, confirm, dismiss]
  )

  return <PostMeetingExtrasContext.Provider value={value}>{children}</PostMeetingExtrasContext.Provider>
}
