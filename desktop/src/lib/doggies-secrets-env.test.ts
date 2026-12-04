// spawnDoggies は呼び出し側が明示した capability だけを Rust host へ解決依頼する（#2181）。
// static command の既定は none で、Keychain IPCも子envへの秘密値露出も0件になる。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Command } from '@tauri-apps/plugin-shell'
import { resolveSecretEnv } from './secrets'
import { recordAppDiagnostic } from './app-log'
import { spawnDoggies } from './doggies'

vi.mock('./secrets', () => ({ resolveSecretEnv: vi.fn() }))
vi.mock('./app-log', () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: vi.fn() }))

const fakeCommand = {
  stdout: { on: vi.fn() },
  stderr: { on: vi.fn() },
  on: vi.fn(),
  spawn: vi.fn().mockResolvedValue({ pid: 1 }),
}

vi.mock('@tauri-apps/plugin-shell', () => ({
  Command: { create: vi.fn(() => fakeCommand) },
}))

const CHILD_ID_ONLY = { DOGGIES_DESKTOP_CHILD_ID: expect.any(String) }

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(resolveSecretEnv).mockResolvedValue({})
})

describe('spawnDoggies の資格情報 capability', () => {
  it.each([
    ['project list', ['project', 'list', '--json']],
    ['list-tree', ['list-tree', '--json', '--', '/project']],
    ['husky list-chats', ['husky', 'list-chats', '--json', '--', '/project']],
    ['husky list-interrupted', ['husky', 'list-interrupted', '--json', '--', '/project']],
    ['shepherd list-recordings', ['shepherd', 'list-recordings', '--json', '--', '/project']],
    ['project settings get', ['project', 'settings', 'get', '--json', '--', '/project', 'type']],
  ])('%s はsecret解決を行わず秘密envも渡さない', async (_name, args) => {
    await spawnDoggies({ repoRoot: '/repo', args, secretCapabilities: [], onEvent: vi.fn() })

    expect(resolveSecretEnv).not.toHaveBeenCalled()
    // 秘密は 1 つも渡らない。渡るのは秘密ではない child_id（#2954）だけ。
    expect(Command.create).toHaveBeenCalledWith('exec-doggies', expect.any(Array), { env: CHILD_ID_ONLY })
  })

  it('Claude capabilityだけをrequest label付きで解決する', async () => {
    vi.mocked(resolveSecretEnv).mockResolvedValue({ CLAUDE_CODE_OAUTH_TOKEN: 'token' })

    await spawnDoggies({
      repoRoot: '/repo',
      args: ['shepherd', 'lead', '--', '/project'],
      secretCapabilities: ['claude'],
      onEvent: vi.fn(),
    })

    expect(resolveSecretEnv).toHaveBeenCalledWith(['claude'], 'shepherd lead')
    expect(Command.create).toHaveBeenCalledWith('exec-doggies', expect.any(Array), {
      env: { CLAUDE_CODE_OAUTH_TOKEN: 'token', ...CHILD_ID_ONLY },
    })
  })

  it('Shepherd の資格情報取得失敗は値を含めず doctor に理由を残す', async () => {
    vi.mocked(resolveSecretEnv).mockRejectedValue(new Error('private token value'))

    await expect(spawnDoggies({
      repoRoot: '/repo',
      args: ['shepherd', 'lead', '--', '/project'],
      secretCapabilities: ['claude'],
      onEvent: vi.fn(),
    })).rejects.toThrow('private token value')

    expect(Command.create).not.toHaveBeenCalled()
    expect(recordAppDiagnostic).toHaveBeenCalledWith(expect.objectContaining({
      event: 'child_error', operation: 'shepherd_lead', error_kind: 'credential',
    }))
    expect(JSON.stringify(vi.mocked(recordAppDiagnostic).mock.calls)).not.toContain('private token value')
  })
})


it('Codex capability を解決しキーを env へ渡す', async () => {
  vi.mocked(resolveSecretEnv).mockResolvedValue({ OPENAI_API_KEY: 'dummy-openai-key' })
  await spawnDoggies({ repoRoot: '/repo', args: ['shepherd', 'lead', '--backend', 'codex', '--', '/project'], secretCapabilities: ['codex'], onEvent: vi.fn() })
  expect(resolveSecretEnv).toHaveBeenCalledWith(['codex'], 'shepherd lead')
  expect(Command.create).toHaveBeenCalledWith('exec-doggies', expect.not.arrayContaining(['dummy-openai-key']), { env: { OPENAI_API_KEY: 'dummy-openai-key', ...CHILD_ID_ONLY } })
})

it.each([
  ['shepherd', 'listen'],
  ['shepherd', 'regenerate-minutes'],
  ['project', 'list'],
])('%s %s の子にも applog と突き合わせる child_id を渡す（#2954）', async (dog, verb) => {
  await spawnDoggies({ repoRoot: '/repo', args: [dog, verb, '--json', '/project'], secretCapabilities: [], diagnosticId: 'child-1', onEvent: vi.fn() })
  expect(Command.create).toHaveBeenCalledWith('exec-doggies', expect.any(Array), { env: { DOGGIES_DESKTOP_CHILD_ID: 'child-1' } })
  // applog に child_spawn が残るのは、観測している shepherd の子だけ（同じ id で突き合わせる）。
  if (dog === 'shepherd') {
    expect(recordAppDiagnostic).toHaveBeenCalledWith(expect.objectContaining({ event: 'child_spawn', child_id: 'child-1' }))
  }
})
