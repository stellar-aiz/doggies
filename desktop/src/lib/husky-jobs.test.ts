import { beforeEach, describe, expect, it, vi } from 'vitest'
import { invoke } from '@tauri-apps/api/core'
import { startHuskyChat, sendHuskyPrompt, stopHuskyTurn, closeHuskyChat, waitHuskyClosed } from './husky-jobs'
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }))
beforeEach(() => vi.mocked(invoke).mockReset())
describe('conversation IPC', () => {
  it('starts a conversation without a prompt or provider token', async () => {
    await startHuskyChat({ jobId: 'row', repoRoot: '/repo', projectDir: '/project', chatKey: 'sk1-key', view: { chatId: 'row' }, backend: 'claude' })
    expect(invoke).toHaveBeenCalledWith('start_husky_chat', { request: {
      jobId: 'row', repoRoot: '/repo', projectDir: '/project', chatKey: 'sk1-key', view: { chatId: 'row' }, backend: 'claude', fixtureHome: undefined,
    } })
  })
  it('uses distinct prompt, stop and close commands', async () => {
    await sendHuskyPrompt({ projectDir: '/project', jobId: 'row', requestId: 'request', text: 'hello', view: {}, generation: 1 })
    await stopHuskyTurn('/project', 'row', 1)
    await closeHuskyChat('/project', 'row', 1)
    expect(vi.mocked(invoke).mock.calls.map(([command]) => command)).toEqual(['send_husky_prompt', 'stop_husky_turn', 'close_husky_chat'])
  })
  it('waits for the owned process to exit before deletion may continue', async () => {
    vi.mocked(invoke).mockResolvedValueOnce({ connection: 'closing' }).mockResolvedValueOnce({ connection: 'closed' })
    await waitHuskyClosed('/project', 'row')
    expect(invoke).toHaveBeenCalledTimes(2)
  })
})
