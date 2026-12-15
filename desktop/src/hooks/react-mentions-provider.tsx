import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { listen, type UnlistenFn } from "@tauri-apps/api/event"
import { ReactMentionsContext, type MentionWatch, type ProjectMentions, type ReactMentionsContextType } from "@/hooks/useReactMentions"
import { useProjects } from "@/hooks/useProjects"
import { appendAppLog, recordAppDiagnostic } from "@/lib/app-log"
import { listConnectors } from "@/lib/connectors"
import type { DoggiesEnvelope } from "@/lib/doggies"
import {
  canReceiveMentions, listMentions, replyMention, runReactWatch,
  type Mention, type MentionAction, type ReactStatus, type ReactWatchRun, type ReactWatchState,
} from "@/lib/react-mentions"
import { REPO_ROOT } from "@/lib/repoRoot"
import { errorUiMessage, uiMessage, type UiText } from "@/lib/ui-message"

const STOPPED_KEY = "doggies.react-mentions.stopped"
const INSTANT_KEY = "doggies.react-mentions.instant"
const EMPTY: ProjectMentions = { watch: null, mentions: [], unreadable: false, errors: {} }
/** 予定外に終わった watch を起動し直すまでの間。1 回だけ。 */
export const RESTART_MS = 60_000
const FAILED = uiMessage("メンションを受け取れませんでした。")
const NOT_FINISHED = uiMessage("処理が最後まで進みませんでした。状態を確かめてください。")

/** 端末に覚えた案件の一覧（止めた案件・即時返答の案件）。 */
function readDirs(key: string): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(key) ?? "[]")
    return Array.isArray(saved) ? saved.filter((v): v is string => typeof v === "string") : []
  } catch { return [] }
}

/** 起動した watch 1 つ。終わりの記録は、これが持つ数で出す。 */
type Watch = {
  run: ReactWatchRun | null
  startedAt: number
  /** こちらが止めた。終わっても予定外とみなさない。 */
  expected: boolean
  /** 終わったら起動し直す（LLM の設定が変わった）。 */
  restart: boolean
  /** 最後に受けた状態。 */
  state: ReactWatchState | null
  received: number
  drafted: number
  failed: number
}

/** 案件 1 つ。描画に使わない物だけを持つ。 */
type Slot = {
  /** メンションを受け取れる connector が入っている（一度わかったら、外したときは watch が not_configured を出す）。 */
  capable: boolean
  checking: boolean
  current: Watch | null
  /** 予定外の終わりを起動し直すまでの待ち。 */
  timer?: ReturnType<typeof setTimeout>
  /** 続けて予定外に終わった回数。起動し直した watch が状態を知らせたとき・利用者の「再開」・LLM の設定の変更で 0 に戻す。 */
  failures: number
  /** 続けて落ちたので、「再開」まで起動しない。 */
  gaveUp: boolean
}

/**
 * Desktop を開いている間、起動してから一度でも開いた案件ごとに `react watch` を 1 つ動かす（#177 第 4 段）。
 *
 * 見に行く間隔・受け取り・下書き作りは watch が持ち、ここは起動と停止と、一覧の読み直しだけを持つ。案件やタブを切り替えても
 * 動き続ける。止めた案件は端末に覚え、開き直しても止まったまま。watch が予定外に終わったら 1 分後に 1 回だけ起動し直し、
 * 続けて落ちたら「再開」まで起動しない（壊れた設定で RunLog が増え続けないように）。LLM の設定が変わったら起動し直す
 * （鍵を起動のときに渡すため）。connector の増減は、動いている watch が回ごとに読み直すので起動し直さない。ただし
 * メンションを受け取れる connector が無かった案件は、次に開くまで確かめ直さない（connector を入れたことを知らせる合図が無い）。
 * 回ごとの記録は watch の RunLog にあり、ここはアプリログの `react_mentions` に起動・終わり・操作だけを残す。
 */
export function ReactMentionsProvider({ children }: { children: ReactNode }) {
  const [projects, setProjects] = useState<Record<string, ProjectMentions>>({})
  // 即時返答の案件。端末の側に置き、案件のフォルダからは変えられない。watch には起動の 1 行と切り替えの 1 行で伝える
  const [wanted, setInstantDirs] = useState<string[]>(() => readDirs(INSTANT_KEY))
  const instantRef = useRef(wanted)
  // 動いている watch が返した、効いているモード（返事が来るまでは確認モード）。動いていない案件は覚えたモードを出す
  const [acked, setAcked] = useState<Record<string, boolean>>({})
  const instant = useMemo(
    () => [...wanted.filter((dir) => !(dir in acked)), ...Object.keys(acked).filter((dir) => acked[dir])],
    [wanted, acked])
  const slots = useRef(new Map<string, Slot>())
  const stopped = useRef<Set<string> | null>(null)
  const isStopped = (dir: string) => (stopped.current ??= new Set(readDirs(STOPPED_KEY))).has(dir)
  const registered = useProjects().projects
  const registeredRef = useRef(registered)
  useEffect(() => { registeredRef.current = registered }, [registered])
  const isRegistered = (dir: string) => registeredRef.current.some((p) => p.path === dir)

  const patch = useCallback((dir: string, change: (cur: ProjectMentions) => Partial<ProjectMentions>) => {
    setProjects((prev) => { const cur = prev[dir] ?? EMPTY; return { ...prev, [dir]: { ...cur, ...change(cur) } } })
  }, [])
  const setWatch = useCallback((dir: string, watch: MentionWatch | null) => patch(dir, () => ({ watch })), [patch])

  // 読み始めた順番。遅れて届いた古い一覧で、新しい状態を上書きしない。
  const asked = useRef(0)
  const applied = useRef(new Map<string, number>())
  /** 送る・片付けるの途中の行（`${dir}::${id}`）。読み直した一覧で、画面の「送っています」を戻さない。 */
  const acting = useRef(new Set<string>())
  /** 一覧を読み直す。読めなければ false。 */
  const refresh = useCallback(async (dir: string) => {
    const order = ++asked.current
    try {
      const { mentions, unreadable } = await listMentions(REPO_ROOT, dir)
      if (order < (applied.current.get(dir) ?? 0)) return true
      applied.current.set(dir, order)
      if (unreadable) recordAppDiagnostic({ event: "react_mentions", mention_action: "list_partial" })
      patch(dir, (cur) => ({
        unreadable,
        mentions: mentions.map((m) => (acting.current.has(`${dir}::${m.id}`) && cur.mentions.find((c) => c.id === m.id)) || m),
      }))
      return true
    } catch {
      recordAppDiagnostic({ event: "react_mentions", mention_action: "list_failed" })
      return false
    }
  }, [patch])

  const startRef = useRef<(dir: string, auto: boolean) => void>(() => {})

  /** 即時返答にするかを端末に覚える。変わらなければ偽。 */
  const saveInstant = useCallback((dir: string, on: boolean) => {
    if (instantRef.current.includes(dir) === on) return false
    const next = on ? [...instantRef.current, dir] : instantRef.current.filter((d) => d !== dir)
    instantRef.current = next
    setInstantDirs(next)
    try { localStorage.setItem(INSTANT_KEY, JSON.stringify(next)) }
    catch { recordAppDiagnostic({ event: "react_mentions", mention_action: "instant_save_failed" }) }
    return true
  }, [])

  /** 終わった watch の記録と、起動し直すかの判断。close と error の両方から来るので、2 回目は何もしない。 */
  const ended = useCallback((dir: string, watch: Watch, code: number | null) => {
    if (!watch.run) return
    watch.run = null
    recordAppDiagnostic({
      event: "react_mentions", mention_action: "exited", expected: watch.expected,
      ...(watch.state && { state: watch.state }), code, duration_ms: Date.now() - watch.startedAt,
      received_count: watch.received, drafted_count: watch.drafted, failed_count: watch.failed,
    })
    const slot = slots.current.get(dir)
    if (!slot || slot.current !== watch) return
    slot.current = null
    setAcked((prev) => { const rest = { ...prev }; delete rest[dir]; return rest })
    void refresh(dir) // 答えている途中で終わった行は、鍵が空いて「順番待ち」に戻る
    if (watch.expected) {
      if (watch.restart && !isStopped(dir) && isRegistered(dir)) startRef.current(dir, false)
      return
    }
    if (!isRegistered(dir)) { slots.current.delete(dir); return }
    if (isStopped(dir)) return
    slot.failures += 1
    if (slot.failures > 1) {
      slot.gaveUp = true
      setWatch(dir, { state: "exited", restarting: false })
      return
    }
    setWatch(dir, { state: "exited", restarting: true })
    slot.timer = setTimeout(() => {
      slot.timer = undefined
      if (slots.current.get(dir) === slot && !slot.current && !isStopped(dir) && isRegistered(dir)) startRef.current(dir, true)
    }, RESTART_MS)
  }, [refresh, setWatch])

  const onEvent = useCallback((dir: string, watch: Watch, envelope: DoggiesEnvelope) => {
    const slot = slots.current.get(dir)
    if (slot?.current !== watch || watch.expected) return
    switch (envelope.event) {
      case "react_status":
        // 起動し直した watch が一度は見に行けた。間を空けた次の予定外の終わりも、1 回は起動し直す
        slot.failures = 0
        watch.state = envelope.payload.state
        setWatch(dir, watchOf(envelope.payload))
        return
      case "react_received":
        watch.received += envelope.payload.received
        void refresh(dir)
        return
      case "react_answering":
        void refresh(dir)
        return
      case "react_drafted":
        if (envelope.payload.status === "draft") watch.drafted += 1
        else watch.failed += 1
        void refresh(dir)
        return
    }
  }, [refresh, setWatch])

  const start = useCallback((dir: string, auto: boolean) => {
    const slot = slots.current.get(dir)
    if (!slot || slot.current) return
    clearTimeout(slot.timer)
    slot.timer = undefined
    const watch: Watch = { run: null, startedAt: Date.now(), expected: false, restart: false, state: null, received: 0, drafted: 0, failed: 0 }
    slot.current = watch
    setAcked((prev) => ({ ...prev, [dir]: false }))
    const current = () => slots.current.get(dir)?.current === watch
    watch.run = runReactWatch({
      repoRoot: REPO_ROOT,
      projectDir: dir,
      instant: instantRef.current.includes(dir),
      onStarted: (backend) => recordAppDiagnostic({
        event: "react_mentions", mention_action: "started", llm_backend: backend, auto_restart: auto, instant: instantRef.current.includes(dir),
      }),
      onMode: (on) => { if (current()) setAcked((prev) => ({ ...prev, [dir]: on })) },
      // モードが分からない watch は止まる（予定外の終わりとして起動し直す）。そのときは確認モードで起動する
      onModeLost: (reason) => {
        recordAppDiagnostic({ event: "react_mentions", mention_action: "mode_lost", mode_reason: reason })
        if (current()) saveInstant(dir, false)
      },
      onEvent: (envelope) => onEvent(dir, watch, envelope),
      onClose: (result) => ended(dir, watch, result?.code ?? null),
      onError: () => ended(dir, watch, null),
    })
  }, [ended, onEvent, saveInstant])
  useEffect(() => { startRef.current = start }, [start])

  /** こちらから止める。`restart` なら、終わった後に起動し直す。 */
  const stopWatch = useCallback((slot: Slot, restart = false) => {
    clearTimeout(slot.timer)
    slot.timer = undefined
    const watch = slot.current
    if (!watch) return
    watch.expected = true
    watch.restart = restart
    watch.run?.stop()
  }, [])

  /** メンションを受け取れる案件。一覧を読み、止めていなければ watch を起動する。 */
  const watchCapable = useCallback((dir: string, slot: Slot) => {
    void refresh(dir)
    if (isStopped(dir)) { setWatch(dir, { state: "stopped" }); return }
    if (slot.current || slot.timer || slot.gaveUp) return
    start(dir, false)
  }, [refresh, setWatch, start])

  const open = useCallback((dir: string) => {
    let slot = slots.current.get(dir)
    if (!slot) {
      slot = { capable: false, checking: false, current: null, failures: 0, gaveUp: false }
      slots.current.set(dir, slot)
    }
    if (slot.capable) { watchCapable(dir, slot); return }
    if (slot.checking) return
    slot.checking = true
    const checked = slot
    listConnectors(REPO_ROOT).then((connectors) => {
      checked.checking = false
      if (slots.current.get(dir) !== checked) return
      // 入っていなければ、次に開いたときに確かめ直す（その間に入れたかもしれない）
      if (!canReceiveMentions(connectors)) return
      checked.capable = true
      watchCapable(dir, checked)
    }).catch(() => {
      checked.checking = false
      recordAppDiagnostic({ event: "react_mentions", mention_action: "connectors_failed" })
    })
  }, [watchCapable])

  const setStopped = useCallback((dir: string, next: boolean) => {
    isStopped(dir) // 保存した一覧を先に読む
    if (next) stopped.current!.add(dir)
    else stopped.current!.delete(dir)
    try { localStorage.setItem(STOPPED_KEY, JSON.stringify([...stopped.current!])) }
    catch { recordAppDiagnostic({ event: "react_mentions", mention_action: "save_failed" }) }
    recordAppDiagnostic({ event: "react_mentions", mention_action: next ? "stopped" : "resumed" })
    const slot = slots.current.get(dir)
    if (!slot) return
    slot.failures = 0
    slot.gaveUp = false
    if (next) {
      stopWatch(slot)
      setWatch(dir, { state: "stopped" })
      return
    }
    // 帯は watch が最初の状態を知らせるまで変えない（設定の無い案件で、一瞬「見ています」と出さない）
    // 止めている途中の watch が残っていれば、終わってから起動する
    if (slot.current?.expected) slot.current.restart = true
    else start(dir, false)
  }, [setWatch, start, stopWatch])

  // 登録から外した案件の watch を止める
  useEffect(() => {
    for (const [dir, slot] of [...slots.current]) {
      if (registered.some((p) => p.path === dir)) continue
      stopWatch(slot)
      if (!slot.current) slots.current.delete(dir)
    }
  }, [registered, stopWatch])

  // LLM の設定（Claude・Codex、モデル）が変わったら、鍵を渡し直すために起動し直す。続けて落ちて止まっていた案件も試し直す。
  useEffect(() => {
    let unlisten: UnlistenFn | undefined
    let gone = false
    void listen("llm-backend-changed", () => {
      for (const [dir, slot] of slots.current) {
        if (isStopped(dir)) continue
        slot.failures = 0
        if (slot.current && !slot.current.expected) stopWatch(slot, true)
        else if (slot.gaveUp) { slot.gaveUp = false; start(dir, false) }
      }
    }).then((stop) => { if (gone) stop(); else unlisten = stop })
      .catch((e: unknown) => {
        const detail = e instanceof Error ? e.message : String(e)
        void appendAppLog(`[react-mentions] llm-backend-changed listener failed: ${detail}`).catch(() => {})
      })
    return () => { gone = true; unlisten?.() }
  }, [start, stopWatch])

  const act = useCallback((dir: string, mention: Mention, action: MentionAction, text: string) => {
    const key = `${dir}::${mention.id}`
    if (acting.current.has(key)) return
    acting.current.add(key)
    // これより前に読み始めた一覧は、送る前の状態なので当てない
    applied.current.set(dir, ++asked.current)
    const sending = action === "send" || action === "resend"
    patch(dir, (cur) => ({
      errors: without(cur.errors, mention.id),
      mentions: sending ? cur.mentions.map((m) => (m.id === mention.id ? { ...m, status: "sending", sent_text: text } : m)) : cur.mentions,
    }))
    const startedAt = Date.now()
    void replyMention(REPO_ROOT, dir, mention, action, text)
      .then((reply): { ok: boolean; error: UiText | null; uncertain: boolean } => ({
        ok: reply.reason === null,
        // 送れたか分からないときは、一覧の状態がそれを示す
        error: reply.reason === null || reply.status === "unconfirmed" ? null : reply.message ?? NOT_FINISHED,
        // 送った・送れたか分からない。断られた（送る前に止まった）ときは元の状態のまま
        uncertain: reply.reason === null || reply.status === "unconfirmed",
      }))
      .catch((e: unknown) => ({ ok: false, error: errorUiMessage(e), uncertain: true }))
      .then(async ({ ok, error, uncertain }) => {
        recordAppDiagnostic({ event: "react_mentions", mention_action: "replied", reply_action: action, ok, duration_ms: Date.now() - startedAt })
        acting.current.delete(key)
        const read = await refresh(dir)
        // 読み直せなければ、送ったかもしれない行は送ったとみなさず「要確認」に、断られた行は元の状態に戻す
        const fallback = sending && !read ? (uncertain ? "unconfirmed" as const : mention.status) : null
        patch(dir, (cur) => ({
          ...(error && { errors: { ...cur.errors, [mention.id]: error } }),
          ...(fallback && { mentions: cur.mentions.map((m) => (m.id === mention.id ? { ...m, status: fallback } : m)) }),
        }))
      })
  }, [patch, refresh])

  // アプリを閉じるときは watch を止める（止められなくても、標準入力が閉じて watch は終わる）。止めるだけで、開く操作は
  // 弾かない（StrictMode では子の effect がこれより先に動き直して、また開く）。案件を忘れるので、次に開けば起動し直す。
  useEffect(() => {
    const current = slots.current
    return () => {
      for (const slot of current.values()) stopWatch(slot)
      current.clear()
    }
  }, [stopWatch])

  const setInstant = useCallback((dir: string, on: boolean) => {
    if (!saveInstant(dir, on)) return
    recordAppDiagnostic({ event: "react_mentions", mention_action: on ? "instant_on" : "instant_off" })
    slots.current.get(dir)?.current?.run?.setInstant(on)
  }, [saveInstant])

  const value = useMemo<ReactMentionsContextType>(
    () => ({ projects, instant, open, setStopped, setInstant, act }), [projects, instant, open, setStopped, setInstant, act])
  return <ReactMentionsContext.Provider value={value}>{children}</ReactMentionsContext.Provider>
}

function without(errors: Record<string, UiText>, id: string): Record<string, UiText> {
  const next = { ...errors }
  delete next[id]
  return next
}

function watchOf(status: ReactStatus): MentionWatch | null {
  switch (status.state) {
    case "not_configured": return null
    case "blocked": return { state: "blocked", message: status.message ?? FAILED }
    case "retrying": return { state: "retrying", message: status.message ?? FAILED }
    case "busy": return { state: "busy" }
    default: return { state: "watching" }
  }
}
