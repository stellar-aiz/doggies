import { useCallback, useEffect, useId, useRef, useState } from "react"
import { invoke, isTauri } from "@tauri-apps/api/core"
import { emit, listen } from "@tauri-apps/api/event"
import { getCurrentWindow } from "@tauri-apps/api/window"
import { recordAppDiagnostic, type AppDiagnostic } from "@/lib/app-log"
import { completionCopy } from "@/components/agent-run-label"
import type { WorkspaceAgentKind } from "@/components/ai-agent/agents"
import type { AgentRun } from "@/hooks/useAgentRuns"

const KEY = "agent-completion-notifications"
const EVENT = "agent-completion-notifications-changed"
// Rust が通知のクリックを受けたときに main ウィンドウへ送る event（payload は token、#2605）。
const ACTIVATED = "notification-activated"
/** 通知 → 終了の記録の表の上限。provider の終了台帳（MAX_FINISHED）と同じ件数を覚える。 */
export const MAX_ACTIVATIONS = 20

// OS 通知の唯一の入口は Rust 側の 4 コマンド（src-tauri/src/notifications、#2546）。renderer は
// その report を表示・保存するだけで、権限の判定も送信結果の記録もネイティブ側が行う。
// 語彙の正本は Rust の `Report`。ここには renderer が読む部分だけを写す（起動形態と backend は
// 画面の分岐に使わないので持たない）。OS の例外文や経路は含まれない。
export type NotificationReport = {
  stage: "status" | "enable" | "send" | "withdraw"
  permission: "granted" | "denied" | "default" | "unsupported" | "unknown"
  outcome?: "accepted" | "rejected" | "refused"
  fault: "none" | "precondition" | "native_exception" | "timeout" | "task_failed"
  error_domain?: string
  error_code?: number
  native_operation?: "create_notifier" | "get_setting" | "initialize_sender"
}

// 設定画面の「OS の通知」1 行（#2582）。default は正常な未決定なので警告にしない。
// denied / unsupported / unknown は対処の案内まで含める。
const OS_STATUS_MESSAGES: Record<NotificationReport["permission"], string> = {
  granted: "OSの通知: 許可されています",
  default: "OSの通知: まだ許可を求めていません（オンにすると確認します）",
  denied: "OSの通知が許可されていません。OSの設定でdoggiesの通知を許可してください。",
  unsupported: "この起動方法では通知を利用できません。インストールしたdoggiesアプリで通知をオンにしてください。",
  unknown: "通知をオンにできませんでした。OSの通知設定の照会に失敗しました。アプリを再起動して再試行し、続く場合はdoctorで通知エラーを確認してください。",
}

export function osStatusMessage(report: NotificationReport): string {
  if (needsWindowsInitialization(report)) return "Windowsの通知送信元を初期化する必要があります。オンを押して初期化してください。"
  return OS_STATUS_MESSAGES[report.permission]
}

function needsWindowsInitialization(report: NotificationReport): boolean {
  return report.stage === "status" && report.permission === "unknown"
    && report.error_domain === "WindowsHRESULT" && report.error_code === -2147023728
    && report.native_operation === "get_setting"
}

// IPC 自体が失敗したときの report。renderer だけで使い、applog には ipc_failed を残す。
const UNCHECKED: NotificationReport = { stage: "status", permission: "unknown", fault: "task_failed" }

function log(outcome: NonNullable<AppDiagnostic["notification_outcome"]>, agent?: WorkspaceAgentKind) {
  // Never log run IDs, project paths, titles, or exception messages.
  recordAppDiagnostic({ event: "completion_notification", notification_outcome: outcome, agent })
}

function restored(): boolean {
  try { return localStorage.getItem(KEY) === "true" }
  catch { log("storage_read_failed"); return false }
}

export function useCompletionNotifications() {
  const [enabled, setEnabledState] = useState(restored)
  const [error, setError] = useState<string | null>(null)
  // 直近に得た OS の report。null は未照会。main 側では照会しないので null のまま（#2546 意思決定 #3）。
  const [osReport, setOsReport] = useState<NotificationReport | null>(null)

  useEffect(() => {
    if (!isTauri()) return
    let disposed = false
    let unlisten: (() => void) | undefined
    void listen<boolean>(EVENT, ({ payload }) => {
      if (!disposed && typeof payload === "boolean") setEnabledState(payload)
    }).then((stop) => {
      if (disposed) stop()
      else {
        unlisten = stop
        // A settings save can happen before the listener is registered.
        setEnabledState(restored())
      }
    }).catch(() => { log("listener_failed") })
    return () => { disposed = true; unlisten?.() }
  }, [])

  const setEnabled = useCallback(async (next: boolean) => {
    setError(null)
    if (next) {
      let report: NotificationReport
      try {
        report = await invoke<NotificationReport>("notification_status")
        if (report.permission === "default" || needsWindowsInitialization(report)) {
          report = await invoke<NotificationReport>("notification_enable")
        }
      } catch {
        report = UNCHECKED
        log("ipc_failed")
      }
      setOsReport(report)
      // Native already recorded launch / permission / fault for doctor; the reason is shown via osReport.
      if (report.permission !== "granted") return
    }
    try { localStorage.setItem(KEY, String(next)) }
    catch {
      setError("通知設定を保存できませんでした。")
      log("storage_write_failed")
      return
    }
    setEnabledState(next)
    log(next ? "enabled" : "disabled")
    try { if (isTauri()) await emit(EVENT, next) }
    catch {
      setError("通知設定は保存されましたが、別ウィンドウへの反映に失敗しました。")
      log("broadcast_failed")
    }
  }, [])

  // OS の許可状態を照会するだけ（要求はしない）。呼ぶのは設定画面だけ。オン操作で得た新しい
  // report を、遅れて返った照会で上書きしない。
  const checkStatus = useCallback(async () => {
    let report: NotificationReport
    try { report = await invoke<NotificationReport>("notification_status") }
    catch { report = UNCHECKED; log("ipc_failed") }
    setOsReport((current) => current ?? report)
  }, [])

  return { enabled, setEnabled, error, osReport, checkStatus }
}

// OS に渡すのは乱数の token だけで、パスや run id は渡さない。クリックで返ってきた token を
// この表で終了の記録に引き戻す。一覧から「終了」で外した作業も、表に残っていれば開ける。
// state は取り下げ（#2618）のためのもの。pending は送信か取り下げの OS 呼び出しの最中。
type Activation = { run: AgentRun; state: "pending" | "delivered" | "kept" }
const activations = new Map<string, Activation>()

export function rememberActivation(run: AgentRun): string {
  const token = crypto.randomUUID()
  activations.set(token, { run, state: "pending" })
  // Map は挿入順なので、先頭が最も古い通知。
  while (activations.size > MAX_ACTIVATIONS) activations.delete(activations.keys().next().value!)
  return token
}

export function activationOf(token: unknown): AgentRun | undefined {
  return typeof token === "string" ? activations.get(token)?.run : undefined
}

export async function sendCompletionNotification(run: AgentRun): Promise<void> {
  // Permission gate, delivery and the accepted/rejected/refused record live in Rust.
  // The title and body are shown by the OS but never logged on either side.
  const token = rememberActivation(run)
  try { await invoke<NotificationReport>("notification_send", { agent: run.agent, ...completionCopy(run), token }) }
  catch { log("ipc_failed", run.agent) }
  const entry = activations.get(token)
  if (entry) entry.state = "delivered"
  // 表示中のまま終わった作業の通知は、送信が終わった時点で取り下げる（#2618 意思決定 3）。
  withdrawIfViewed()
}

/** A visible work surface, identified at the same granularity as its run. */
export type ViewedWork = Pick<AgentRun, "projectPath" | "agent" | "target">

/** A target-specific notification is seen only when that exact view is on screen. */
export function isViewed(run: AgentRun, viewed: ViewedWork): boolean {
  if (run.projectPath !== viewed.projectPath || run.agent !== viewed.agent) return false
  if (!run.target) return true
  if (!viewed.target || run.target.kind !== viewed.target.kind) return false
  switch (run.target.kind) {
    case "thread": return viewed.target.kind === "thread" && run.target.chatId === viewed.target.chatId
    case "minutes-correction": return viewed.target.kind === "minutes-correction" && run.target.chatKey === viewed.target.chatKey
    case "meeting": return viewed.target.kind === "meeting" && run.target.meetingId === viewed.target.meetingId
    case "home": return true
  }
}

/**
 * 画面に出ている作業の通知を OS から取り下げる（#2618）。OS が受け付けた token だけ表から外す。
 * 断られた token は表に残してクリックで開ける状態を保ち、同じ通知を何度も頼まない
 * （意思決定 2）。IPC 自体が失敗したときだけ、次の機会にもう一度頼む。
 */
export async function withdrawViewedNotifications(viewed: ViewedWork): Promise<void> {
  const entries = [...activations].filter(([, a]) => a.state === "delivered" && isViewed(a.run, viewed))
  if (entries.length === 0) return
  for (const [, a] of entries) a.state = "pending"
  try {
    const report = await invoke<NotificationReport>("notification_withdraw", { tokens: entries.map(([token]) => token) })
    for (const [token, a] of entries) {
      if (report.outcome === "accepted") activations.delete(token)
      else a.state = "kept"
    }
  } catch {
    for (const [, a] of entries) a.state = "delivered"
    log("ipc_failed", viewed.agent)
  }
}

// The central pane and an overlaid minutes dialog can both be visible. Their owners
// publish visibility independently; the notification layer decides which run matches.
const screen: { viewed: Map<string, ViewedWork>; focused: boolean } = { viewed: new Map(), focused: false }

function withdrawIfViewed() {
  if (screen.focused) for (const viewed of screen.viewed.values()) void withdrawViewedNotifications(viewed)
}

export function useRegisterViewedWork(viewed: ViewedWork | null) {
  const source = useId()
  const { projectPath, agent, target } = viewed ?? {}
  const targetKind = target?.kind
  const targetId = target?.kind === "thread" ? target.chatId : target?.kind === "minutes-correction" ? target.chatKey
    : target?.kind === "meeting" ? target.meetingId : undefined
  useEffect(() => {
    if (projectPath && agent) screen.viewed.set(source, {
      projectPath, agent,
      target: targetKind === "thread" && targetId !== undefined ? { kind: "thread", chatId: targetId }
        : targetKind === "minutes-correction" && targetId !== undefined ? { kind: "minutes-correction", chatKey: targetId }
          : targetKind === "meeting" && targetId !== undefined ? { kind: "meeting", meetingId: targetId }
          : targetKind === "home" ? { kind: "home" }
            : undefined,
    })
    else screen.viewed.delete(source)
    withdrawIfViewed()
    return () => { screen.viewed.delete(source) }
  }, [source, projectPath, agent, targetKind, targetId])
}

/**
 * doggies のウィンドウが前面にあり、通知した作業が画面に出たら、その通知を取り下げる（#2618）。
 * 照合し直すのは、表示が変わったとき・前面に戻ったとき・通知の送信が終わったとき。
 */
export function useWithdrawViewedNotifications(viewed: ViewedWork | null) {
  useRegisterViewedWork(viewed)

  useEffect(() => {
    if (!isTauri()) return
    let disposed = false
    let unlisten: (() => void) | undefined
    const setFocused = (focused: boolean) => {
      if (disposed) return
      screen.focused = focused
      withdrawIfViewed()
    }
    const window = getCurrentWindow()
    void window.isFocused().then(setFocused).catch(() => { log("listener_failed") })
    void window.onFocusChanged(({ payload }) => setFocused(payload)).then((stop) => {
      if (disposed) stop()
      else unlisten = stop
    }).catch(() => { log("listener_failed") })
    return () => {
      disposed = true
      unlisten?.()
      screen.focused = false
    }
  }, [])
}

/**
 * 通知のクリックを待ち受け、一覧の行クリックと同じ遷移（`open`）を呼ぶ。`open` は遷移先の
 * プロジェクトが無ければ false、未保存編集で移動をキャンセルしたら "cancelled" を返す。
 * token が表に無い（起動前の通知・上限で落ちた）ときは、
 * Rust がウィンドウを前面に出したところで終える。
 */
export function useNotificationActivation(open: (run: AgentRun) => boolean | "cancelled" | Promise<boolean | "cancelled">) {
  const latest = useRef(open)
  useEffect(() => { latest.current = open }, [open])

  useEffect(() => {
    if (!isTauri()) return
    let disposed = false
    let unlisten: (() => void) | undefined
    void listen<string>(ACTIVATED, ({ payload }) => {
      const run = activationOf(payload)
      if (!run) { log("activation_unknown"); return }
      void Promise.resolve(latest.current(run)).then((opened) => {
        if (opened === "cancelled") log("activation_cancelled", run.agent)
        else log(opened ? "activation_opened" : "activation_project_missing", run.agent)
      })
    }).then((stop) => {
      if (disposed) stop()
      else unlisten = stop
    }).catch(() => { log("listener_failed") })
    return () => { disposed = true; unlisten?.() }
  }, [])
}
