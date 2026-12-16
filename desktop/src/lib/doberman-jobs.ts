/** Doberman-owned transport. Rust snapshots are the sole execution state. */
import { invoke } from '@tauri-apps/api/core'
import { resolveLlmBackend } from './llm-backend'
export type DobermanTurn = {
  turnKey: string; prompt: string; text: string; startedAt: number; receivedAt: number; sent: boolean
  status: 'submitted' | 'streaming' | 'completed' | 'stopped' | 'failed' | 'not_sent' | 'unconfirmed'
  stopRequested: boolean
  activity?: { tool?: string; input_hint?: string } | null
  result?: { history_persisted?: boolean; key_context_changed?: boolean | null; memory_changed?: boolean | null; proposal_revision?: string; proposal_outcome?: 'published' | 'no_change' | 'failed' | 'applied' | 'dismissed' | 'tidy_answered' | 'busy'; reason?: string } | null
}
export type DobermanJob = {
  jobId: string; projectDir: string; chatKey: string; generation: number; revision: number
  connection: 'starting' | 'ready' | 'closing' | 'closed'; canSend: boolean; ended: boolean
  warnings?: { key: string; title?: string; impact: string; remedy: string }[]
  turns: DobermanTurn[]; title?: string | null; error?: string | null; runlogDir?: string | null
  /** 会話を始めた backend。開いた後に始めた会話を閉じた後で再開するのに使う（#180）。 */
  backend?: 'claude' | 'codex' | null
}
export const newKey = (prefix: 'sk1' | 'tk1') => `${prefix}-${crypto.randomUUID().replaceAll('-', '')}`
/** 会話が最後に示した更新案の版。あれば更新案の会話で、返信は提案のロックを取る（#259）。 */
export const proposalRevisionOf = (turns: readonly DobermanTurn[]) => [...turns].reverse().find(turn => turn.result?.proposal_revision)?.result?.proposal_revision
export const turnRunning = (turn?: DobermanTurn) => turn?.status === 'submitted' || turn?.status === 'streaming'
export const jobRunning = (job: DobermanJob) => turnRunning(job.turns.at(-1))
export function mergeSnapshot(previous: DobermanJob | undefined, next: DobermanJob): DobermanJob {
  if (previous && (previous.generation > next.generation || (previous.generation === next.generation && previous.revision >= next.revision))) return previous
  return next
}
export async function startDobermanChat(projectDir: string, chatKey: string, requireExisting: boolean, repoRoot: string, savedBackend?: 'claude' | 'codex' | null): Promise<DobermanJob> {
  if (requireExisting && !savedBackend) throw new Error('保存済み会話の backend を確認できません。')
  const value = await resolveLlmBackend(repoRoot, projectDir, savedBackend)
  return invoke('start_doberman_chat', { request: { projectDir, chatKey, requireExisting, repoRoot, backend: value, jobId: `${projectDir}::${chatKey}`, fixtureHome: import.meta.env.VITE_DOGGIES_FIXTURE_HOME || undefined } })
}
/** busy は提案のロックを取れず始まらなかったターン（#259。未送信で終わり、会話は閉じない）。 */
export const proposalBusy = (turn?: DobermanTurn) => turn?.status === 'not_sent' && turn.result?.proposal_outcome === 'busy'
export function sendDobermanPrompt(job: DobermanJob, text: string, reviewMinutes = false, proposalRevision?: string, turnKey = newKey('tk1')): Promise<DobermanJob> {
  return invoke('send_doberman_prompt', { request: { projectDir: job.projectDir, jobId: job.jobId, turnKey, generation: job.generation, text, reviewMinutes, ...(proposalRevision !== undefined && { proposalRevision }) } })
}
export function sendDobermanContextProposal(job: DobermanJob, displayText: string): Promise<DobermanJob> {
  return invoke('send_doberman_prompt', { request: {
    projectDir: job.projectDir, jobId: job.jobId, turnKey: newKey('tk1'), generation: job.generation,
    text: displayText, contextProposal: true,
  } })
}
export function listDobermanJobs(jobs: Record<string, DobermanJob> = {}): Promise<DobermanJob[]> { return invoke('list_doberman_jobs', { known: Object.fromEntries(Object.values(jobs).map(j => [j.jobId, [j.generation, j.revision]])) }) }
export function stopDobermanTurn(job: DobermanJob): Promise<void> { return invoke('stop_doberman_turn', { projectDir: job.projectDir, jobId: job.jobId, generation: job.generation }) }
export async function closeDobermanChat(job: DobermanJob): Promise<void> {
  const args = { projectDir: job.projectDir, jobId: job.jobId, generation: job.generation }
  await invoke('close_doberman_chat', args)
  const deadline = Date.now() + 35_000
  while ((await invoke<DobermanJob>('get_doberman_job', args)).connection !== 'closed') {
    if (Date.now() > deadline) throw new Error('会話の終了を確認できません。再試行してください。')
    await new Promise(resolve => setTimeout(resolve, 100))
  }
}

export function forgetDobermanChat(job: DobermanJob): Promise<void> { return invoke('forget_doberman_chat', { projectDir: job.projectDir, jobId: job.jobId, generation: job.generation }) }
