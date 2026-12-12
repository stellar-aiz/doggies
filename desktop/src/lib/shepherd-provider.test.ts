import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SpawnDoggiesOptions } from './doggies'

const state = vi.hoisted(() => ({ backend: null as string | null, wait: null as Promise<string | null> | null }))
const spawn = vi.hoisted(() => vi.fn(async (_options: SpawnDoggiesOptions) => {
  void _options
  return { kill: vi.fn(), terminate: vi.fn() }
}))
const setting = vi.hoisted(() => vi.fn(async () => state.wait ? await state.wait : state.backend))
const diagnostic = vi.hoisted(() => vi.fn())
vi.mock('./doggies', () => ({ spawnDoggies: spawn }))
vi.mock('./project-settings', () => ({ getProjectSetting: setting }))
vi.mock('./project-files', () => ({ readProjectFile: vi.fn() }))
vi.mock('./app-log', () => ({ recordAppDiagnostic: diagnostic }))

import { runChatMinutes, runIngest, runPostMeetingExtras, runRegenerateMinutes, runShepherdLead, runShepherdListen } from './shepherd'

const base = { repoRoot: '/repo', projectDir: '/project', onEvent: vi.fn(), onClose: vi.fn(), onError: vi.fn() }
const flush = async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve() }
const calls = () => spawn.mock.calls.map(([options]) => options)

beforeEach(() => {
  state.backend = null
  state.wait = null
  spawn.mockClear()
  setting.mockClear()
  diagnostic.mockClear()
  base.onError.mockClear()
  base.onClose.mockClear()
})

describe('Shepherd の backend 選択 (#2757)', () => {
  it.each(['claude', 'codex'] as const)('6経路の引数と秘密要求が %s に一致する', async (backend) => {
    state.backend = backend
    runShepherdListen(base)
    const lead = runShepherdLead(base)
    runRegenerateMinutes({ ...base, sessionTs: '20261026-100000' })
    runIngest({ ...base, filePath: '/project/transcript.txt' })
    runChatMinutes(base)
    runPostMeetingExtras({ ...base, sessionTs: '20261026-100000', minutesRel: '1_Communication/Minutes/a.md', steps: ['meeting_diagram'] })
    await flush()
    expect(setting).toHaveBeenCalledTimes(6)
    expect(calls()).toHaveLength(6)
    for (const options of calls()) {
      expect(options.args.slice(0, 4)).toEqual(['shepherd', expect.any(String), '--backend', backend])
      expect(options.secretCapabilities).toEqual([backend])
    }
    expect(diagnostic.mock.calls.filter(([value]) => value.event === 'shepherd_backend')).toHaveLength(6)
    // lead の完了はこのテストでは待たない。
    void lead.promise.catch(() => {})
  })

  it('チャットの議事録は取り込みと JSON の出力を付けて起動する（#164）', async () => {
    runChatMinutes(base)
    await flush()
    expect(calls()[0].args).toEqual(['shepherd', 'chat-minutes', '--backend', expect.any(String), '--fetch', '--json', '--', '/project'])
  })

  it('不正な backend は子を起動せず、理由を返す', async () => {
    state.backend = 'unknown'
    runShepherdListen(base)
    await flush()
    expect(calls()).toEqual([])
    expect(base.onError).toHaveBeenCalledWith(expect.objectContaining({ message: '未対応の backend 設定です。' }))
    expect(base.onClose).toHaveBeenCalledWith({ code: null, signal: null })
  })

  it('設定待ちに停止した会議を後から起動しない', async () => {
    let complete!: (value: string | null) => void
    state.wait = new Promise((resolve) => { complete = resolve })
    const run = runShepherdListen(base)
    run.stop()
    complete('codex')
    await flush()
    expect(calls()).toEqual([])
    expect(base.onClose).toHaveBeenCalledWith({ code: 0, signal: null })
  })

  it('PDF だけなら秘密を要求せず、未知の step は要求する', async () => {
    runPostMeetingExtras({ ...base, sessionTs: '20261026-100000', minutesRel: 'm.md', steps: ['pdf'] })
    await flush()
    expect(calls()[0].secretCapabilities).toEqual([])
    runPostMeetingExtras({ ...base, sessionTs: '20261026-100000', minutesRel: 'm.md', steps: ['future_step'] })
    await flush()
    expect(calls()[1].secretCapabilities).toEqual(['claude'])
  })

  it('会議から渡された backend を追加成果物に固定し、設定を再読しない', async () => {
    state.backend = 'claude'
    runPostMeetingExtras({ ...base, sessionTs: '20261026-100000', minutesRel: 'm.md', steps: ['meeting_diagram'], backend: 'codex' })
    await flush()
    expect(setting).not.toHaveBeenCalled()
    expect(calls()[0].args).toContain('codex')
    expect(calls()[0].secretCapabilities).toEqual(['codex'])
  })
})
