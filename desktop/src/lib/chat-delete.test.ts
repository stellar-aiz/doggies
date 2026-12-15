import { beforeEach, expect, it, vi } from 'vitest'
import { deleteHuskyChat } from './chat-delete'
import { spawnDoggies, type SpawnDoggiesOptions, type DoggiesEnvelope } from './doggies'
import { appendAppLog } from './app-log'

vi.mock('./doggies', () => ({ spawnDoggies: vi.fn() }))
vi.mock('./app-log', () => ({ appendAppLog: vi.fn().mockResolvedValue(undefined) }))
let callbacks: SpawnDoggiesOptions
const options = { repoRoot: '/repo', projectDir: '/p', chatKey: 'nk1-' + 'a'.repeat(64) }
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(spawnDoggies).mockImplementation(async (args) => {
    callbacks = args
    return { kill: vi.fn(), terminate: vi.fn(), writeLine: vi.fn() }
  })
})
function terminal(payload: unknown = { chat_key: options.chatKey }) {
  callbacks.onEvent({ event: 'chat_deleted', payload } as DoggiesEnvelope)
}
it('waits for a clean close and sends only the exact canonical key', async () => {
  let done = false
  const promise = deleteHuskyChat(options).then(() => { done = true })
  expect(callbacks.args).toEqual(['husky', 'delete-chat', '--chat-key', options.chatKey, '--json', '--', '/p'])
  terminal()
  await Promise.resolve()
  expect(done).toBe(false)
  callbacks.onClose?.({ code: 0, signal: null })
  await promise
  expect(done).toBe(true)
})
it.each([null, {}, [], { chat_key: 3 }, { chat_key: ' ' }, { chat_key: 'other' }])(
  'rejects invalid terminal payload %j', async (payload) => {
    const promise = deleteHuskyChat(options)
    terminal(payload)
    await expect(promise).rejects.toThrow('会話を削除できませんでした')
    expect(appendAppLog).toHaveBeenCalled()
    expect(vi.mocked(appendAppLog).mock.calls.flat().join()).not.toContain(options.chatKey)
  },
)
it.each(['duplicate', 'error', 'unparseable', 'onError', 'nonzero', 'missing'])('rejects %s', async (fault) => {
  const promise = deleteHuskyChat(options)
  if (fault !== 'missing') terminal()
  if (fault === 'duplicate') terminal()
  if (fault === 'error') callbacks.onEvent({ event: 'error', payload: { message: 'body secret' } } as DoggiesEnvelope)
  if (fault === 'unparseable') callbacks.onUnparseableLine?.('body secret')
  if (fault === 'onError') callbacks.onError?.(new Error('body secret'))
  callbacks.onClose?.({ code: fault === 'nonzero' ? 1 : 0, signal: null })
  await expect(promise).rejects.toThrow()
  expect(vi.mocked(appendAppLog).mock.calls.flat().join()).not.toContain('body secret')
})
