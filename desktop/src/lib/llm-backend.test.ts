import { beforeEach, expect, it, vi } from 'vitest'
import { spawnLlmDoggies } from './llm-backend'
import { getProjectSetting } from './project-settings'
import { spawnDoggies } from './doggies'

vi.mock('./project-settings', () => ({ getProjectSetting: vi.fn() }))
vi.mock('./doggies', () => ({ spawnDoggies: vi.fn() }))

beforeEach(() => vi.resetAllMocks())

it.each([[null, 'claude'], ['codex', 'codex']] as const)('選択された backend と資格情報を揃える: %s', async (configured, expected) => {
  vi.mocked(getProjectSetting).mockResolvedValue(configured)
  await spawnLlmDoggies({ repoRoot: '/r', projectDir: '/p', args: ['shepherd', 'lead', '--', '/p'], onEvent: vi.fn() })
  expect(spawnDoggies).toHaveBeenCalledWith(expect.objectContaining({
    args: ['shepherd', 'lead', '--backend', expected, '--', '/p'],
    secretCapabilities: [expected],
  }))
})

it('未知の backend は起動せず拒否する', async () => {
  vi.mocked(getProjectSetting).mockResolvedValue('unsupported')
  await expect(spawnLlmDoggies({ repoRoot: '/r', projectDir: '/p', args: ['shepherd', 'lead'], onEvent: vi.fn() })).rejects.toThrow()
  expect(spawnDoggies).not.toHaveBeenCalled()
})
