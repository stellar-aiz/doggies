/** Doberman-owned transport. Rust snapshots are the sole execution state. */
import { invoke } from '@tauri-apps/api/core'
import { resolveLlmBackend } from './llm-backend'
export type DobermanTurn = {
  turnKey: string; prompt: string; text: string; startedAt: number; receivedAt: number; sent: boolean
  status: 'submitted' | 'streaming' | 'completed' | 'stopped' | 'failed' | 'not_sent' | 'unconfirmed'
  stopRequested: boolean
  activity?: { tool?: string; input_hint?: string } | null
  result?: { history_persisted?: boolean; key_context_changed?: boolean | null; memory_changed?: boolean | null; proposal_revision?: string; proposal_outcome?: 'published' | 'no_change' | 'failed' | 'applied' | 'dismissed'; reason?: string } | null
}
export type DobermanJob = {
  jobId: string; projectDir: string; chatKey: string; generation: number; revision: number
  connection: 'starting' | 'ready' | 'closing' | 'closed'; canSend: boolean; ended: boolean
  warnings?: { key: string; title?: string; impact: string; remedy: string }[]
  turns: DobermanTurn[]; title?: string | null; error?: string | null; runlogDir?: string | null
}
export const newKey = (prefix: 'sk1' | 'tk1') => `${prefix}-${crypto.randomUUID().replaceAll('-', '')}`
export const turnRunning = (turn?: DobermanTurn) => turn?.status === 'submitted' || turn?.status === 'streaming'
export const jobRunning = (job: DobermanJob) => turnRunning(job.turns.at(-1))
export function mergeSnapshot(previous: DobermanJob | undefined, next: DobermanJob): DobermanJob {
  if (previous && (previous.generation > next.generation || (previous.generation === next.generation && previous.revision >= next.revision))) return previous
  return next
}
/** 会話を始める。返す job には、始めた backend を添える（閉じた後の再開に使う。#180）。 */
export async function startDobermanChat(projectDir: string, chatKey: string, requireExisting: boolean, repoRoot: string, savedBackend?: 'claude' | 'codex' | null): Promise<DobermanJob & { backend: 'claude' | 'codex' }> {
  if (requireExisting && !savedBackend) throw new Error('保存済み会話の backend を確認できません。')
  const value = await resolveLlmBackend(repoRoot, projectDir, savedBackend)
  const job = await invoke<DobermanJob>('start_doberman_chat', { request: { projectDir, chatKey, requireExisting, repoRoot, backend: value, jobId: `${projectDir}::${chatKey}`, fixtureHome: import.meta.env.VITE_DOGGIES_FIXTURE_HOME || undefined } })
  return { ...job, backend: value }
}
export function sendDobermanPrompt(job: DobermanJob, text: string, reviewMinutes = false, proposalRevision?: string): Promise<DobermanJob> {
  return invoke('send_doberman_prompt', { request: { projectDir: job.projectDir, jobId: job.jobId, turnKey: newKey('tk1'), generation: job.generation, text, reviewMinutes, ...(proposalRevision !== undefined && { proposalRevision }) } })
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
