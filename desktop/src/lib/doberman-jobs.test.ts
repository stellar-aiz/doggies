import { expect, it, vi } from 'vitest'
import { listDobermanJobs, mergeSnapshot, startDobermanChat, type DobermanJob } from './doberman-jobs'
const invoke = vi.hoisted(() => vi.fn().mockResolvedValue([]))
const getProjectSetting = vi.hoisted(() => vi.fn().mockResolvedValue(null))
vi.mock('@tauri-apps/api/core', () => ({ invoke }))
vi.mock('./project-settings', () => ({ getProjectSetting }))
const job: DobermanJob = { jobId: '/project::key', projectDir: '/project', chatKey: 'key', generation: 2, revision: 8, connection: 'ready', canSend: true, ended: false, turns: [] }
it('rejects older generations even when their revision is higher', () => {
  expect(mergeSnapshot(job, { ...job, generation: 1, revision: 100 })).toBe(job)
  expect(mergeSnapshot(job, { ...job, revision: 7 })).toBe(job)
  expect(mergeSnapshot(job, { ...job, generation: 3, revision: 1 })).toMatchObject({ generation: 3, revision: 1 })
})
it('sends known revisions by application job identity and requests all on remount', async () => {
  await listDobermanJobs({ key: job })
  expect(invoke).toHaveBeenLastCalledWith('list_doberman_jobs', { known: { '/project::key': [2, 8] } })
  await listDobermanJobs()
  expect(invoke).toHaveBeenLastCalledWith('list_doberman_jobs', { known: {} })
})
it('uses the resolved project backend for new and resumed chats unless a backend is pinned (Issue #383)', async () => {
  getProjectSetting.mockResolvedValueOnce('codex')
  await startDobermanChat('/project', 'sk1-key', false, '/repo')
  expect(invoke).toHaveBeenLastCalledWith('start_doberman_chat', { request: expect.objectContaining({ backend: 'codex', requireExisting: false }) })
  getProjectSetting.mockResolvedValueOnce('codex')
  await startDobermanChat('/project', 'sk1-key', true, '/repo')
  expect(invoke).toHaveBeenLastCalledWith('start_doberman_chat', { request: expect.objectContaining({ backend: 'codex', requireExisting: true }) })
  await startDobermanChat('/project', 'sk1-key', false, '/repo', 'claude')
  expect(invoke).toHaveBeenLastCalledWith('start_doberman_chat', { request: expect.objectContaining({ backend: 'claude' }) })
  expect(getProjectSetting).toHaveBeenCalledTimes(2)
})
