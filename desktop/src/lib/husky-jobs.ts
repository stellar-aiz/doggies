/** Conversation transport. Rust owns lifetime and serialized stdin, Python owns
 * conversation identity. Polling snapshots survives renderer reload. */
import { invoke } from '@tauri-apps/api/core'
import { resolveLlmBackend } from './llm-backend'
export type HuskyTurnStatus = 'submitted' | 'streaming' | 'ready' | 'error'
export type HuskyRetry = { attempt?: number | null; maxAttempts?: number | null; cause?: string | null }
export type HuskyJobSnapshot = {
  jobId: string
  generation: number
  projectDir: string
  backend?: 'claude' | 'codex'
  view: unknown
  revision: number
  chatKey?: string | null
  pid: number
  runlogDir?: string | null
  connection: 'starting' | 'ready' | 'closing' | 'closed'
  turn?: {
    requestId: string
    turnKey?: string | null
    view: unknown
    status: HuskyTurnStatus
    text?: string
    activity?: { tool?: string; hint?: string } | null
    /** provider の再試行の知らせ（#3103）。次の応答・tool 活動・ターン終了で Rust が消す。 */
    retry?: HuskyRetry | null
    result?: { turn_key?: string; text?: string; stopped?: boolean; stop_result?: 'not_sent' | 'stopped' | 'completed' | 'limit'; outcome?: string; reason?: string | null; limit_name?: string | null; history_persisted?: boolean } | null
    stopRequested: boolean
  } | null
  title?: string | null
  warnings: { title?: string; impact?: string; remedy?: string }[]
  error?: string | null
  // 元の会話には続けられない理由の名前（Issue #383）。あれば分岐の操作を出す。
  forkReason?: string | null
  closedAt?: number | null
  /** 最新の文脈の消費（#136）。会話に 1 つ持ち、次の依頼の間も残る。未受信は null、取得失敗の後は percentage が null。 */
  contextUsage?: { percentage: number | null } | null
}
export type StartHuskyChatRequest = {
  jobId: string; repoRoot: string; projectDir: string; chatKey?: string; view: unknown; backend?: 'claude' | 'codex'
}
export async function startHuskyChat(request: StartHuskyChatRequest): Promise<HuskyJobSnapshot> {
  const backend = await resolveLlmBackend(request.repoRoot, request.projectDir, request.backend)
  return invoke('start_husky_chat', { request: { ...request, backend, fixtureHome: import.meta.env.VITE_DOGGIES_FIXTURE_HOME || undefined } })
}
export function sendHuskyPrompt(request: { projectDir: string; jobId: string; requestId: string; text: string; view: unknown; generation: number }): Promise<HuskyJobSnapshot> {
  return invoke('send_husky_prompt', { request })
}
export function listHuskyJobs(projectDir: string): Promise<HuskyJobSnapshot[]> { return invoke('list_husky_jobs', { projectDir }) }
export function getHuskyJob(projectDir: string, jobId: string): Promise<HuskyJobSnapshot> { return invoke('get_husky_job', { projectDir, jobId }) }
export function stopHuskyTurn(projectDir: string, jobId: string, generation: number): Promise<void> { return invoke('stop_husky_turn', { projectDir, jobId, generation }) }
export function closeHuskyChat(projectDir: string, jobId: string, generation: number): Promise<void> { return invoke('close_husky_chat', { projectDir, jobId, generation }) }
export async function waitHuskyClosed(projectDir: string, jobId: string): Promise<void> {
  const deadline = Date.now() + 35_000
  while ((await getHuskyJob(projectDir, jobId)).connection !== 'closed') {
    if (Date.now() > deadline) throw new Error('会話の終了を待っています。もう一度お試しください。')
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
}
