// runChatCommand（shepherd correct）の結果の確定点（#2319）。
// 1 回の起動で turn_completed が複数回出ても最初の 1 つで確定させず、プロセスが閉じた時点の
// 最後の turn_completed で resolve する。
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { SpawnDoggiesOptions } from './doggies'

const spawn = vi.hoisted(() => ({ options: null as SpawnDoggiesOptions | null }))
const settings = vi.hoisted(() => ({ backend: 'claude' as string | null }))
vi.mock('./project-settings', () => ({ getProjectSetting: vi.fn(async () => settings.backend) }))
vi.mock('./doggies', () => ({
  spawnDoggies: vi.fn(async (options: SpawnDoggiesOptions) => {
    spawn.options = options
    return { kill: vi.fn().mockResolvedValue(undefined), terminate: vi.fn() }
  }),
}))

import { runShepherdCorrect } from './chat'

const flush = () => new Promise((r) => setTimeout(r, 0))
const turn = (text: string, sessionId = 's1') =>
  ({ event: 'turn_completed', ts: '', level: 'info', stage: null, payload: { session_id: sessionId, text } }) as never

beforeEach(() => {
  spawn.options = null
  settings.backend = 'claude'
})

describe('runChatCommand の結果の確定点', () => {
  it('Codex では Claude secret を読まず backend を固定する', async () => {
    settings.backend = 'codex'
    const run = runShepherdCorrect({ repoRoot: '/r', projectDir: '/p', prompt: 'x', minutesPath: 'minutes.md', conversationKey: 'key' })
    await flush()
    expect(spawn.options?.secretCapabilities).toEqual(['codex'])
    expect(spawn.options?.args).toContain('codex')
    spawn.options!.onEvent(turn('応答'))
    spawn.options!.onClose!({ code: 0, signal: null })
    await run.promise
  })

  it('Claude では Claude secret を渡す', async () => {
    const run = runShepherdCorrect({ repoRoot: '/r', projectDir: '/p', prompt: 'x', minutesPath: 'minutes.md', conversationKey: 'key' })
    await flush()
    expect(spawn.options?.secretCapabilities).toEqual(['claude'])
    spawn.options!.onEvent(turn('応答'))
    spawn.options!.onClose!({ code: 0, signal: null })
    await run.promise
  })

  it('turn_completed が複数回出ても、閉じた時点の最後の 1 つで resolve する', async () => {
    const run = runShepherdCorrect({ repoRoot: '/r', projectDir: '/p', prompt: 'x', minutesPath: 'minutes.md', conversationKey: 'key' })
    await flush()
    let settled = false
    void run.promise.then(() => (settled = true))
    spawn.options!.onEvent(turn('1 つ目'))
    await flush()
    expect(settled).toBe(false)
    spawn.options!.onEvent(turn('2 つ目', 's2'))
    spawn.options!.onClose!({ code: 0, signal: null })
    await expect(run.promise).resolves.toMatchObject({ text: '2 つ目', sessionId: 's2' })
  })

  it('turn_completed より前の error はその場で reject する', async () => {
    const run = runShepherdCorrect({ repoRoot: '/r', projectDir: '/p', prompt: 'x', minutesPath: 'minutes.md', conversationKey: 'key' })
    await flush()
    spawn.options!.onEvent({ event: 'error', ts: '', level: 'error', stage: null, payload: { message: '壊れた' } } as never)
    await expect(run.promise).rejects.toThrow('壊れた')
  })

  it('turn_completed の後の error は応答を無効にしない（従来どおり）', async () => {
    const run = runShepherdCorrect({ repoRoot: '/r', projectDir: '/p', prompt: 'x', minutesPath: 'minutes.md', conversationKey: 'key' })
    await flush()
    spawn.options!.onEvent(turn('応答'))
    spawn.options!.onEvent({ event: 'error', ts: '', level: 'error', stage: null, payload: { message: '後始末の失敗' } } as never)
    spawn.options!.onClose!({ code: 1, signal: null })
    await expect(run.promise).resolves.toMatchObject({ text: '応答' })
  })

  it('turn_completed の無いまま閉じたら reject する', async () => {
    const run = runShepherdCorrect({ repoRoot: '/r', projectDir: '/p', prompt: 'x', minutesPath: 'minutes.md', conversationKey: 'key' })
    await flush()
    spawn.options!.onClose!({ code: 1, signal: null })
    await expect(run.promise).rejects.toThrow('closed without emitting turn_completed')
  })
})
