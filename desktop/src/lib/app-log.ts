// アプリ本体のログディレクトリ（release ビルドでも `tauri_plugin_log` が書き込む OS 標準の
// ログディレクトリ。macOS: `~/Library/Logs/{bundleIdentifier}`、Windows:
// `%LOCALAPPDATA%\{bundleIdentifier}\logs\`）の絶対パスを取得する（#1744）。
// 実体は Rust 側 custom command（`src-tauri/src/applog.rs`）。

import { invoke } from '@tauri-apps/api/core'

export function getAppLogDir(): Promise<string> {
  return invoke('app_log_dir')
}

// 1 行をアプリログへ追記する（#1763）。doggies CLI の stderr を捨てずに残すための口で、
// 「アプリログを開く」ボタンで開発者が受け取れる唯一の記録になる場面がある（confined
// 再実行より前に落ちると、プロジェクト内 RunLog は 1 行も書かれない）。
export function appendAppLog(message: string): Promise<void> {
  return invoke('app_log_write', { message })
}

type AppAgent = 'meeting' | 'work' | 'dev' | 'plan'

/** チャットの議事録の終わり方。no_result = 終わりの行が来ないままプロセスが終わった。 */
export type ChatMinutesOutcome = 'completed' | 'nothing_new' | 'failed' | 'stopped' | 'no_result'

/** Fixed diagnostic fields only. Native adds instance/PID/window to every record (#2414). */
export type AppDiagnostic = {
  event: 'renderer_error' | 'renderer_rejection' | 'child_spawn' | 'child_close' | 'child_error' |
    'pane_layout' | 'window_layout' | 'child_kill' | 'child_terminate' | 'listen_session' | 'listen_stop' | 'listen_kill' |
    'completion_notification' | 'post_meeting_extras' | 'connector_settings' | 'shepherd_backend' | 'plugin_action' |
    'regenerate_requested' | 'network_status' | 'listen_back' | 'agent_tab' | 'chat_minutes' | 'react_mentions'
  llm_backend?: 'claude' | 'codex'
  // OS が通知するオンライン状態（#3103）。install 時の値と遷移ごとに 1 件。
  online?: boolean
  secrets_requested?: boolean
  // Renderer-side preference and IPC facts only. Permission, launch form and the
  // accepted/rejected/refused delivery result are native records (event=notification, #2546).
  // activation_* is where a notification click led (#2605, #2820): opened, cancelled, unknown token, or project gone.
  notification_outcome?: 'storage_read_failed' | 'listener_failed' | 'storage_write_failed' | 'broadcast_failed' |
    'enabled' | 'disabled' | 'ipc_failed' | 'activation_opened' | 'activation_cancelled' | 'activation_unknown' | 'activation_project_missing'
  // 会議後に作るものの選択（#2544）。action は shown（選択を出した）/ decided（何を作るか決まった）/
  // launched（起動した）/ finished（終わった）/ skipped（作らなかった）。decision は決まり方、
  // steps は項目名（議事録の中身やパスは載せない）。
  extras_action?: 'shown' | 'decided' | 'launched' | 'finished' | 'skipped'
  extras_source?: 'meeting' | 'regenerate' | 'import'
  extras_decision?: 'confirmed' | 'untouched' | 'modified_unconfirmed' | 'dismissed'
  extras_steps?: string[]
  extras_reason?: 'minutes_not_written' | 'catalog_unavailable' | 'busy' | 'spawn_failed' | 'nothing_selected' | 'cli_skipped'
  agent?: AppAgent
  // 犬のタブ切替え（Issue #213）。切替え元・先と、操作の受付から切替え先を反映した後の
  // 最初の描画直前までの ms（描画時間の近似値）。案件のパス・名前・会話内容は載せない。
  from?: AppAgent
  to?: AppAgent
  duration_ms?: number
  // チャットから議事録を作る操作（#164）。list_failed = connector の一覧を読めず、項目を出せなかった。
  // 件数だけで、日付・connector 名・失敗の文は載せない（それらは RunLog）。語彙の手引きは core/doctor/shepherd/chat-minutes.md。
  chat_action?: 'list_failed' | 'requested' | 'finished'
  chat_outcome?: ChatMinutesOutcome
  fetched_count?: number
  fetch_failed_count?: number
  made_count?: number
  // チャットのメンションの見張り（react watch）と返信（#177）。started / exited = watch の起動と終わり（expected は
  // こちらが止めた、auto_restart は予定外の終わりの 1 分後の起動し直し）、state は終わる前の最後の状態。件数と所要時間
  // だけで、本文・名前・ID・connector 名・失敗の文は載せない（それらは watch・reply の RunLog）。list_failed は一覧を読めなかった、
  // list_partial は読めなかった connector がある（読めた行は出した）。instant_on / instant_off は利用者が即時返答を切り替えた、
  // instant_save_failed はその切り替えを端末に覚えられなかった（save_failed は止めた案件の一覧）。started の instant は
  // 起動したときのモード。mode_lost は watch のモードを確かめられなかったので止めた（mode_reason が理由。確認モードで起動
  // し直す）。手引きは core/doctor/shared/react.md。
  mention_action?: 'started' | 'exited' | 'stopped' | 'resumed' | 'save_failed' | 'list_failed' | 'list_partial' | 'connectors_failed'
    | 'replied' | 'instant_on' | 'instant_off' | 'instant_save_failed' | 'mode_lost'
  mode_reason?: 'write_failed' | 'no_reply' | 'mismatch'
  state?: 'watching' | 'busy' | 'not_configured' | 'blocked' | 'retrying'
  reply_action?: 'send' | 'resend' | 'delivered' | 'discard'
  expected?: boolean
  auto_restart?: boolean
  instant?: boolean
  received_count?: number
  drafted_count?: number
  // plugin の入口（#2716）。plugin 名と動作と件数だけ。入力値・引数・パスは載せない。
  action?: 'list_failed' | 'ran' | 'refused' | 'granted' | 'grant_failed'
  plugin?: string
  ok?: boolean
  granted_count?: number
  // 通知先の設定欄（#2611）。動作と件数だけ。key 名・値・パスは載せない。
  settings_action?: 'loaded' | 'load_failed' | 'saved' | 'save_failed'
  connector_count?: number
  changed_count?: number
  failed_count?: number
  pane_mode?: 'desktop' | 'mobile'
  pane_id?: 'project-navigation' | 'project-tree' | 'session-list' | 'minutes-list' | 'md-preview-aside'
  pane_action?: 'restore' | 'restore_invalid' | 'storage_read_failed' | 'storage_write_failed' | 'commit' | 'reset' | 'cancel' | 'open' | 'close' | 'toggle' | 'visibility' | 'clamp'
  // Numeric-only renderer geometry (#2834); never element text or paths.
  height?: number
  viewport_width?: number
  viewport_height?: number
  root_width?: number
  root_height?: number
  scroll_x?: number
  scroll_y?: number
  scroll_width?: number
  scroll_height?: number
  region_index?: number
  overflow?: boolean
  width?: number
  preferred_width?: number
  container_width?: number
  visible?: boolean
  operation?: string
  selected_count?: number
  argv_chars?: number
  failure_stage?: 'spawn' | 'stdin_write'
  os_error?: number
  error_kind?: 'credential'
  child_id?: string
  child_pid?: number
  session?: string | null
  // listen_back（#3474）は終了処理中の「戻る」を押した画面: 会議中の画面の終了処理中 / 会議後の処理の画面。
  reason?: 'end_button' | 'stop_and_start' | 'force_button' | 'programmatic' | 'before_session' | 'sentinel' |
    'back_while_stopping' | 'back_while_post'
  code?: number | null
  signal?: number | null
  error_type?: 'error' | 'string' | 'opaque' | 'resource'
  file?: 'app_source' | 'app_bundle' | 'external' | 'unavailable'
  line?: number
  column?: number
}

export function recordAppDiagnostic(fields: AppDiagnostic): void {
  // Never serialize an exception/rejection value, argv, projectDir or question.
  // Catch both sync failures and rejected IPC without logging another error.
  try { void appendAppLog(`desktop_lifecycle ${JSON.stringify(fields)}`).catch(() => {}) }
  catch { /* Observability must not interrupt the observed operation. */ }
}

export function installRendererDiagnostics(target: Window = window): () => void {
  const error = (event: ErrorEvent | Event) => {
    if (!(event instanceof ErrorEvent)) {
      recordAppDiagnostic({ event: 'renderer_error', error_type: 'resource' })
      return
    }
    let file: AppDiagnostic['file'] = 'unavailable'
    try {
      const url = new URL(event.filename)
      file = url.origin !== target.location.origin ? 'external' : url.pathname.startsWith('/src/') ? 'app_source' : 'app_bundle'
    } catch { /* filename may be absent; do not save its contents. */ }
    recordAppDiagnostic({ event: 'renderer_error', error_type: 'error', file, line: event.lineno, column: event.colno })
  }
  const rejection = (event: PromiseRejectionEvent) => {
    recordAppDiagnostic({ event: 'renderer_rejection', error_type: event.reason instanceof Error ? 'error' : typeof event.reason === 'string' ? 'string' : 'opaque' })
  }
  target.addEventListener('error', error, true)
  target.addEventListener('unhandledrejection', rejection)
  return () => {
    target.removeEventListener('error', error, true)
    target.removeEventListener('unhandledrejection', rejection)
  }
}

// doctor が「その時刻に OS がオフラインだった」と読めるように、メイン画面だけが install する
// （#3103）。オフラインで起動した場合も残るよう、install 時の値も 1 件書く。
export function installNetworkDiagnostics(target: Window = window): () => void {
  const record = () => recordAppDiagnostic({ event: 'network_status', online: target.navigator.onLine })
  target.addEventListener('online', record)
  target.addEventListener('offline', record)
  record()
  return () => {
    target.removeEventListener('online', record)
    target.removeEventListener('offline', record)
  }
}
