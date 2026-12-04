import { beforeEach, describe, expect, it, vi } from 'vitest'
import { getModels, invalidateModels, subscribeModelsInvalidation, __testing } from './models'
import type { DoggiesModelEntry } from './models'
import * as doggies from './doggies'
import type { DoggiesEnvelope } from './doggies'

function emit(envelope: DoggiesEnvelope) {
  vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
    options.onEvent(envelope)
    return {} as never
  })
}

const listed = (models: DoggiesModelEntry[]): DoggiesEnvelope => ({
  event: 'models_listed',
  ts: '2026-01-01T00:00:00.000',
  level: 'info',
  stage: null,
  payload: { models },
})

const SAMPLE: DoggiesModelEntry[] = [
  { dog: 'husky', stage: 'chat', backend: 'claude', model: 'opus', source: 'frontmatter' },
  { dog: 'shepherd', stage: 'pre-meeting', backend: 'claude', model: 'opus', source: 'frontmatter' },
]

describe('getModels', () => {
  beforeEach(() => {
    __testing.resetModelsCache()
    vi.restoreAllMocks()
  })

  it('models list --json の models_listed を resolve する', async () => {
    emit(listed(SAMPLE))
    const result = await getModels('/repo')
    expect(result).toEqual(SAMPLE)
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ repoRoot: '/repo', args: ['models', 'list', '--json'] })
    )
  })

  it('projectDir を渡すと引数末尾に付く', async () => {
    emit(listed(SAMPLE))
    await getModels('/repo', '/proj')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ args: ['models', 'list', '--json', '/proj'] })
    )
  })

  it('結果をメモ化し、2 回目は subprocess を再起動しない', async () => {
    emit(listed(SAMPLE))
    await getModels('/repo')
    await getModels('/repo')
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(1)
  })

  it('失敗するとキャッシュを残さず次回再試行できる', async () => {
    vi.spyOn(doggies, 'spawnDoggies').mockRejectedValueOnce(new Error('spawn failed'))
    await expect(getModels('/repo')).rejects.toThrow('spawn failed')

    emit(listed(SAMPLE))
    const result = await getModels('/repo')
    expect(result).toEqual(SAMPLE)
  })

  it('result を出さずに close した場合は reject する', async () => {
    vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
      options.onClose?.({ code: 0, signal: null })
      return {} as never
    })
    await expect(getModels('/repo')).rejects.toThrow('closed without emitting a result')
  })

  it('CLI の error イベントは message を投げて reject する', async () => {
    emit({
      event: 'error',
      ts: '2026-01-01T00:00:00.000',
      level: 'error',
      stage: null,
      payload: { message: 'boom' },
    })
    await expect(getModels('/repo')).rejects.toThrow('boom')
  })

  it('invalidate 後は購読者へ一度通知し、新世代の呼び出しを再び共有する', async () => {
    emit(listed(SAMPLE))
    await getModels('/repo')
    const subscriber = vi.fn()
    const unsubscribe = subscribeModelsInvalidation(subscriber)

    invalidateModels()
    expect(subscriber).toHaveBeenCalledTimes(1)
    emit(listed(SAMPLE))
    await Promise.all([getModels('/repo'), getModels('/repo')])
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(2)

    unsubscribe()
    invalidateModels()
    expect(subscriber).toHaveBeenCalledTimes(1)
  })

  it('旧世代の失敗が新世代 cache を消さない', async () => {
    let rejectOld!: (error: Error) => void
    vi.spyOn(doggies, 'spawnDoggies')
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectOld = reject }))
      .mockImplementationOnce(async (options) => {
        options.onEvent(listed(SAMPLE))
        return {} as never
      })
    const old = getModels('/repo')
    invalidateModels()
    const current = getModels('/repo')
    rejectOld(new Error('old failed'))

    await expect(old).rejects.toThrow('old failed')
    await expect(current).resolves.toEqual(SAMPLE)
    await getModels('/repo')
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(2)
  })
})
