import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as doggies from './doggies'
import type { DoggiesEnvelope, SpawnDoggiesOptions } from './doggies'
import { spawnOneShot } from './doggies-oneshot'

const env = (event: string, payload: unknown = {}): DoggiesEnvelope =>
  ({ event, ts: '2026-01-01T00:00:00.000', level: 'info', stage: null, payload }) as unknown as DoggiesEnvelope

const pick = (e: DoggiesEnvelope) => (e.event === 'settings_saved' ? { value: 'ok' } : undefined)

/** spawnDoggies を差し替え、渡された options に対して script を流す。 */
function mockSpawn(script: (o: SpawnDoggiesOptions) => void) {
  return vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (o) => {
    queueMicrotask(() => script(o))
    return { kill: async () => {}, terminate: async () => {} } as unknown as doggies.DoggiesHandle
  })
}

describe('spawnOneShot', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('pick が値を返した envelope で resolve し、引数をそのまま spawn に渡す', async () => {
    const spy = mockSpawn((o) => { o.onEvent?.(env('stream_started')); o.onEvent?.(env('settings_saved')) })
    await expect(spawnOneShot('/r', ['a', 'b'], 'closed', pick)).resolves.toBe('ok')
    expect(spy.mock.calls[0][0]).toMatchObject({ repoRoot: '/r', args: ['a', 'b'] })
  })

  it('cwd を渡すと spawn にそのまま届き、省けば undefined（#2716）', async () => {
    const spy = mockSpawn((o) => o.onEvent?.(env('settings_saved')))
    await spawnOneShot('/r', ['a'], 'closed', pick, { cwd: '/project', stdinLine: '{"x":1}' })
    expect(spy.mock.calls[0][0]).toMatchObject({ cwd: '/project', stdinLine: '{"x":1}' })
    await spawnOneShot('/r', ['a'], 'closed', pick)
    expect(spy.mock.calls[1][0].cwd).toBeUndefined()
  })

  it('pick が error を返したら reject、error イベントも message で reject', async () => {
    mockSpawn((o) => o.onEvent?.(env('stream_started')))
    await expect(spawnOneShot('/r', [], 'closed', () => ({ error: new Error('refused') }))).rejects.toThrow('refused')
    mockSpawn((o) => o.onEvent?.(env('error', { message: 'boom' })))
    await expect(spawnOneShot('/r', [], 'closed', pick)).rejects.toThrow('boom')
  })

  it('結果なしに非 0 exit で close したら closedMessage で reject', async () => {
    mockSpawn((o) => o.onClose?.({ code: 1, signal: null }))
    await expect(spawnOneShot('/r', [], 'doggies x closed without emitting a result', pick)).rejects.toThrow(
      'doggies x closed without emitting a result',
    )
  })

  it('JSON でない行は無視され、結果なしの close で reject', async () => {
    mockSpawn((o) => { o.onUnparseableLine?.('not json'); o.onClose?.({ code: 0, signal: null }) })
    await expect(spawnOneShot('/r', [], 'closed', pick)).rejects.toThrow('closed')
  })

  it('onError と spawn 失敗は Error に包んで reject', async () => {
    mockSpawn((o) => o.onError?.('spawn failed'))
    await expect(spawnOneShot('/r', [], 'closed', pick)).rejects.toThrow('spawn failed')
    vi.spyOn(doggies, 'spawnDoggies').mockRejectedValue(new Error('no binary'))
    await expect(spawnOneShot('/r', [], 'closed', pick)).rejects.toThrow('no binary')
  })
})
