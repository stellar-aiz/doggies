import { beforeEach, expect, it, vi } from 'vitest'
import { forkChat } from './chat-fork'
import { spawnDoggies, type SpawnDoggiesOptions, type DoggiesEnvelope } from './doggies'
import { appendAppLog } from './app-log'

// Issue #383: 分岐は fork-chat を 1 回だけ呼び、作った会話の鍵を返す。LLM の認証は渡さない。
vi.mock('./doggies', () => ({ spawnDoggies: vi.fn() }))
vi.mock('./app-log', () => ({ appendAppLog: vi.fn().mockResolvedValue(undefined) }))
let callbacks: SpawnDoggiesOptions
const source = 'sk1-' + 'a'.repeat(32)
const created = 'sk1-' + 'b'.repeat(32)
const options = { repoRoot: '/repo', projectDir: '/p', dog: 'husky' as const, source, backend: 'codex' as const }
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(spawnDoggies).mockImplementation(async (args) => {
    callbacks = args
    return { kill: vi.fn(), terminate: vi.fn() }
  })
})
function terminal(payload: unknown = { chat_key: created, source_key: source, backend: 'codex' }) {
  callbacks.onEvent({ event: 'chat_forked', payload } as DoggiesEnvelope)
}

it.each(['husky', 'doberman'] as const)('%s: returns the new key only after a clean close', async (dog) => {
  const promise = forkChat({ ...options, dog })
  expect(callbacks.args).toEqual([dog, 'fork-chat', '--from', source, '--backend', 'codex', '--json', '--', '/p'])
  expect(callbacks.secretCapabilities).toEqual([])
  terminal()
  callbacks.onClose?.({ code: 0, signal: null })
  await expect(promise).resolves.toBe(created)
})

it.each([null, {}, { chat_key: ' ', source_key: source, backend: 'codex' },
  { chat_key: created, source_key: 'other', backend: 'codex' }, { chat_key: created, source_key: source, backend: 'claude' }])(
  'rejects an invalid terminal %j', async (payload) => {
    const promise = forkChat(options)
    terminal(payload)
    callbacks.onClose?.({ code: 0, signal: null })
    await expect(promise).rejects.toThrow('新しい会話を作れませんでした')
  },
)

it.each(['duplicate', 'error', 'unparseable', 'onError', 'nonzero', 'missing'])('rejects %s without logging bodies', async (fault) => {
  const promise = forkChat(options)
  if (fault !== 'missing') terminal()
  if (fault === 'duplicate') terminal()
  if (fault === 'error') callbacks.onEvent({ event: 'error', payload: { message: 'body secret' } } as DoggiesEnvelope)
  if (fault === 'unparseable') callbacks.onUnparseableLine?.('body secret')
  if (fault === 'onError') callbacks.onError?.(new Error('body secret'))
  callbacks.onClose?.({ code: fault === 'nonzero' ? 1 : 0, signal: null })
  await expect(promise).rejects.toThrow()
  expect(vi.mocked(appendAppLog).mock.calls.flat().join()).not.toContain('body secret')
})
