import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { HuskyMentionsContext, type HuskyMentionsContextType, type MentionWatch, type ProjectMentions } from "@/hooks/useHuskyMentions"
import { useProjects } from "@/hooks/useProjects"
import { recordAppDiagnostic } from "@/lib/app-log"
import { listConnectors } from "@/lib/connectors"
import type { HuskyMentionReceived } from "@/lib/doggies"
import {
  CHECK_LIMIT_MS, canReceiveMentions, isMoving, judgeCheck, listMentions, mentionDelay, replyMention, runAnswerMentions,
  type Mention, type MentionAction, type MentionCheck,
} from "@/lib/husky-mentions"
import { REPO_ROOT } from "@/lib/repoRoot"
import { errorUiMessage, uiMessage, type UiText } from "@/lib/ui-message"

const STOPPED_KEY = "doggies.husky-mentions.stopped"
const EMPTY: ProjectMentions = { watch: null, mentions: [], errors: {}, answeringSince: null }
const KEEP_MS = 24 * 60 * 60_000
const FAILED = uiMessage("メンションの受け取りか、下書き作りが最後まで進みませんでした。")
const NOT_FINISHED = uiMessage("処理が最後まで進みませんでした。状態を確かめてください。")

function readStopped(): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(STOPPED_KEY) ?? "[]")
    return Array.isArray(saved) ? saved.filter((v): v is string => typeof v === "string") : []
  } catch { return [] }
}

/** 見回りの状態。案件ごとに 1 つ。描画に使わない物だけを持つ。 */
type Loop = {
  timer?: ReturnType<typeof setTimeout>
  /** 走っている回の上限。 */
  limit?: ReturnType<typeof setTimeout>
  running: boolean
  /** 続けて失敗した回数。次の回までの間隔を決める。 */
  failures: number
  /** メンションを受け取れる connector がある。 */
  supported: boolean
  /** 走っている間に「もう一度」を頼まれた。 */
  again: boolean
  /** 設定が足りないので、次の回を予約していない。 */
  waiting: boolean
}

/**
 * Desktop を開いている間、起動してから一度でも開いた案件のメンションを 1 分ごとに見に行く（#177 第 3 段）。
 *
 * 次の回は、前の回が終わってから予約するので重ならない。案件やタブを切り替えても続く。止めた案件は、走っている回を
 * 最後まで待ち、次から見に行かない。何も無い回は CLI が実行ログを残さないので、回ごとの記録はアプリログの
 * `husky_mentions` だけになる。
 */
export function HuskyMentionsProvider({ children }: { children: ReactNode }) {
  const [projects, setProjects] = useState<Record<string, ProjectMentions>>({})
  const loops = useRef(new Map<string, Loop>())
  const stopped = useRef<Set<string> | null>(null)
  const isStopped = (dir: string) => (stopped.current ??= new Set(readStopped())).has(dir)
  const disposed = useRef(false)
  const registered = useProjects().projects
  const registeredRef = useRef(registered)
  useEffect(() => { registeredRef.current = registered }, [registered])

  const patch = useCallback((dir: string, change: (cur: ProjectMentions) => Partial<ProjectMentions>) => {
    setProjects((prev) => { const cur = prev[dir] ?? EMPTY; return { ...prev, [dir]: { ...cur, ...change(cur) } } })
  }, [])

  // 最後に読んだ一覧と、読み始めた順番。遅れて届いた古い一覧で、新しい状態を上書きしない。
  const listed = useRef(new Map<string, Mention[]>())
  const asked = useRef(0)
  const applied = useRef(new Map<string, number>())
  /** 一覧を読み直す。読めなければ false。 */
  const refresh = useCallback(async (dir: string) => {
    const order = ++asked.current
    try {
      const mentions = await listMentions(REPO_ROOT, dir)
      if (order < (applied.current.get(dir) ?? 0)) return true
      applied.current.set(dir, order)
      listed.current.set(dir, mentions)
      patch(dir, () => ({ mentions }))
      return true
    } catch {
      recordAppDiagnostic({ event: "husky_mentions", mention_action: "list_failed" })
      return false
    }
  }, [patch])

  // 何も無い回は一覧を読み直さない。読むのは、初めてのとき、24 時間を過ぎて一覧から外れる物が出たとき、ほかの処理
  // （前に開いていた Desktop が残した下書き作りなど）の途中の物があるときだけ。
  const refreshIfNeeded = useCallback(async (dir: string, changed: boolean) => {
    const shown = listed.current.get(dir)
    const stale = shown?.some((m) => isMoving(m) || m.status !== "unconfirmed" && Date.now() - Date.parse(m.at) > KEEP_MS)
    if (changed || !shown || stale) await refresh(dir)
  }, [refresh])

  const checkRef = useRef<(dir: string) => void>(() => {})
  const schedule = useCallback((dir: string, ms: number) => {
    const loop = loops.current.get(dir)
    if (!loop || disposed.current) return
    clearTimeout(loop.timer)
    loop.timer = setTimeout(() => checkRef.current(dir), ms)
  }, [])

  /** 1 回見に行き、次の回を予約する。設定が足りない・止めたときは予約しない。 */
  const check = useCallback((dir: string) => {
    const loop = loops.current.get(dir)
    if (!loop || loop.running || isStopped(dir) || disposed.current) return
    if (!registeredRef.current.some((p) => p.path === dir)) { loops.current.delete(dir); return }
    loop.running = true
    const startedAt = Date.now()
    const received: HuskyMentionReceived[] = []
    let answering = 0
    let finished: boolean | null = null
    let wireError: string | null = null
    let unusable = 0
    let settled = false
    const settle = async (code: number | null) => {
      if (settled) return
      settled = true
      clearTimeout(loop.limit)
      const result = judgeCheck(received, answering, finished, wireError)
      const news = received.reduce((n, r) => n + (r.received ?? 0), 0)
      recordAppDiagnostic({
        event: "husky_mentions", mention_action: "checked", mention_outcome: result.outcome,
        received_count: news, answering_count: answering,
        ...(unusable > 0 && { unusable_count: unusable }), duration_ms: Date.now() - startedAt, ...(code !== null && { code }),
      })
      loop.running = false
      if (disposed.current) return
      const failing = result.outcome === "failed" || result.outcome === "no_result"
      loop.failures = failing ? loop.failures + 1 : 0
      patch(dir, (cur) => ({ answeringSince: null, watch: isStopped(dir) ? cur.watch : watchOf(result) }))
      if (result.outcome !== "not_configured") await refreshIfNeeded(dir, answering > 0 || news > 0 || failing)
      if (loop.again) { loop.again = false; schedule(dir, 0); return }
      loop.waiting = result.outcome === "blocked" || result.outcome === "not_configured"
      if (loop.waiting) return
      schedule(dir, Math.max(mentionDelay(loop.failures) - (Date.now() - startedAt), 1_000))
    }
    const run = runAnswerMentions({
      repoRoot: REPO_ROOT,
      projectDir: dir,
      onEvent: (envelope) => {
        if (envelope.event === "husky_mentions_received") received.push(envelope.payload)
        else if (envelope.event === "husky_mentions_answering") {
          answering = envelope.payload.count
          if (answering > 0) {
            patch(dir, () => ({ answeringSince: startedAt }))
            void refresh(dir)
          }
        } else if (envelope.event === "husky_mentions_finished") {
          finished = envelope.payload.ok
          unusable = envelope.payload.unusable ?? 0
        }
        else if (envelope.event === "error") wireError = envelope.payload.message
      },
      onClose: (result) => void settle(result?.code ?? null),
      onError: () => void settle(null),
    })
    loop.limit = setTimeout(() => { run.cancel(); void settle(null) }, CHECK_LIMIT_MS)
  }, [patch, refresh, refreshIfNeeded, schedule])
  useEffect(() => { checkRef.current = check }, [check])

  const checkNow = useCallback((dir: string) => {
    const loop = loops.current.get(dir)
    if (!loop?.supported) return
    if (loop.running) { loop.again = true; return }
    loop.failures = 0
    loop.waiting = false
    schedule(dir, 0)
  }, [schedule])

  const open = useCallback((dir: string) => {
    const known = loops.current.get(dir)
    if (known?.supported) {
      if (known.waiting) checkNow(dir)
      return
    }
    if (known?.running) return
    const loop: Loop = { running: true, failures: 0, supported: false, again: false, waiting: false }
    loops.current.set(dir, loop)
    listConnectors(REPO_ROOT).then((connectors) => {
      loop.running = false
      if (disposed.current || !canReceiveMentions(connectors)) return
      loop.supported = true
      if (isStopped(dir)) {
        patch(dir, () => ({ watch: { state: "stopped" } }))
        void refreshIfNeeded(dir, true)
      } else schedule(dir, 0)
    }).catch(() => {
      loop.running = false
      recordAppDiagnostic({ event: "husky_mentions", mention_action: "connectors_failed" })
    })
  }, [checkNow, patch, refreshIfNeeded, schedule])

  // 設定は組織の単位でも保存されるので、開いたことのある案件を全部確かめ直す
  const settingsSaved = useCallback(() => {
    for (const [dir, loop] of [...loops.current]) {
      if (loop.running) loop.again = true // 走っている回は、古い設定で始まっているかもしれない
      else open(dir)
    }
  }, [open])

  const setStopped = useCallback((dir: string, next: boolean) => {
    isStopped(dir) // 保存した一覧を先に読む
    if (next) stopped.current!.add(dir)
    else stopped.current!.delete(dir)
    try { localStorage.setItem(STOPPED_KEY, JSON.stringify([...stopped.current!])) }
    catch { recordAppDiagnostic({ event: "husky_mentions", mention_action: "save_failed" }) }
    recordAppDiagnostic({ event: "husky_mentions", mention_action: next ? "stopped" : "resumed" })
    patch(dir, () => ({ watch: { state: next ? "stopped" : "watching" } }))
    if (next) clearTimeout(loops.current.get(dir)?.timer)
    else checkNow(dir)
  }, [checkNow, patch])

  const acting = useRef(new Set<string>())
  const act = useCallback((dir: string, mention: Mention, action: MentionAction, text: string) => {
    const key = `${dir}::${mention.id}`
    if (acting.current.has(key)) return
    acting.current.add(key)
    const sending = action === "send" || action === "resend"
    patch(dir, (cur) => ({
      errors: without(cur.errors, mention.id),
      mentions: sending ? cur.mentions.map((m) => (m.id === mention.id ? { ...m, status: "sending", sent_text: text } : m)) : cur.mentions,
    }))
    const startedAt = Date.now()
    void replyMention(REPO_ROOT, dir, mention, action, text)
      .then((reply): { ok: boolean; error: UiText | null } => ({
        ok: reply.reason === null,
        // 送れたか分からないときは、一覧の状態がそれを示す
        error: reply.reason === null || reply.status === "unconfirmed" ? null : reply.message ?? NOT_FINISHED,
      }))
      .catch((e: unknown) => ({ ok: false, error: errorUiMessage(e) }))
      .then(async ({ ok, error }) => {
        recordAppDiagnostic({ event: "husky_mentions", mention_action: "replied", reply_action: action, ok, duration_ms: Date.now() - startedAt })
        const read = await refresh(dir)
        patch(dir, (cur) => ({
          ...(error && { errors: { ...cur.errors, [mention.id]: error } }),
          // 読み直せなければ、送ったとみなさず「要確認」にする
          ...(!read && sending && { mentions: cur.mentions.map((m) => (m.id === mention.id ? { ...m, status: "unconfirmed" as const } : m)) }),
        }))
        acting.current.delete(key)
      })
  }, [patch, refresh])

  useEffect(() => {
    disposed.current = false
    const current = loops.current
    return () => {
      disposed.current = true
      for (const loop of current.values()) { clearTimeout(loop.timer); clearTimeout(loop.limit) }
      current.clear()
    }
  }, [])

  const value = useMemo<HuskyMentionsContextType>(
    () => ({ projects, open, settingsSaved, setStopped, retry: checkNow, act }), [projects, open, settingsSaved, setStopped, checkNow, act])
  return <HuskyMentionsContext.Provider value={value}>{children}</HuskyMentionsContext.Provider>
}

function without(errors: Record<string, UiText>, id: string): Record<string, UiText> {
  const next = { ...errors }
  delete next[id]
  return next
}

function watchOf(check: MentionCheck): MentionWatch | null {
  switch (check.outcome) {
    case "not_configured": return null
    case "blocked": return { state: "blocked", message: check.message ?? FAILED }
    case "failed":
    case "no_result": return { state: "retrying", message: check.message ?? FAILED }
    default: return { state: "watching" }
  }
}
