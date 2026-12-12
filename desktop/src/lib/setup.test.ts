import { describe, expect, it, vi } from 'vitest'
import {
  runSetupFromPack,
  runShepherdSetup,
  assetLabel,
  installedPlugins,
  isModelAsset,
  isPackPluginAsset,
  shepherdSetupPhase,
  parsePluginAsset,
  applySetupEvent,
  applySetupExit,
  applySetupFailure,
  combineSetupStates,
  initialSetupState,
  normalizeSetupError,
  serializeSetupDiagnostics,
  type SetupState,
} from './setup'
import type { DoggiesEnvelope } from './doggies'
import * as doggies from './doggies'
import { announcePluginsChanged } from './plugins'

vi.mock('./plugins', () => ({ announcePluginsChanged: vi.fn(async () => {}) }))

describe('依存パックからの取り込みの後の合図（#74）', () => {
  it.each([0, 1])('AC-3: runSetupFromPack が終わったら（code=%s）呼び手の onClose の後に plugin の入れ替えを知らせる', async (code) => {
    vi.mocked(announcePluginsChanged).mockClear()
    const spawn = vi.spyOn(doggies, 'spawnDoggies').mockResolvedValue({} as never)
    const order: string[] = []
    vi.mocked(announcePluginsChanged).mockImplementation(async () => { order.push('announce') })
    await runSetupFromPack('C:/deps-pack', { repoRoot: '/repo', onEvent: () => {}, onClose: () => { order.push('close') } })
    const options = spawn.mock.calls[0][0]
    expect(options.args).toEqual(['deps', 'ensure', '--pack', 'C:/deps-pack', '--json'])
    expect(announcePluginsChanged).not.toHaveBeenCalled()
    options.onClose?.({ code, signal: null })
    expect(order).toEqual(['close', 'announce'])
    spawn.mockRestore()
  })

  it('ダウンロードでの取得（runShepherdSetup）は plugin を入れないので知らせない', async () => {
    vi.mocked(announcePluginsChanged).mockClear()
    const spawn = vi.spyOn(doggies, 'spawnDoggies').mockResolvedValue({} as never)
    await runShepherdSetup({ repoRoot: '/repo', onEvent: () => {}, onClose: () => {} })
    spawn.mock.calls[0][0].onClose?.({ code: 0, signal: null })
    expect(announcePluginsChanged).not.toHaveBeenCalled()
    spawn.mockRestore()
  })
})

const BASE = { ts: '2026-01-01T00:00:00.000', stage: null } as const

const stream = (): DoggiesEnvelope => ({
  ...BASE,
  event: 'stream_started',
  level: 'info',
  payload: { doggies_version: '0.3.1', protocol_version: 1 },
})

// asset_queued/asset_download_started/asset_download_completed は event 名以外
// 完全に同一の形（{ asset }）なので 1 個の factory にまとめる。
const assetEvent = (
  event: 'asset_queued' | 'asset_download_started' | 'asset_download_completed',
  asset: string,
): DoggiesEnvelope => ({ ...BASE, event, level: 'info', payload: { asset } })

const failed = (asset: string, error: string): DoggiesEnvelope => ({
  ...BASE,
  event: 'asset_download_failed',
  level: 'error',
  payload: { asset, error },
})

const setupCompleted = (succeeded: string[], failedAssets: string[]): DoggiesEnvelope => ({
  ...BASE,
  event: 'setup_completed',
  level: 'info',
  payload: { succeeded, failed: failedAssets },
})

describe('applySetupEvent', () => {
  it('stream_started で idle から running に遷移する', () => {
    const state = applySetupEvent(initialSetupState, stream())
    expect(state.phase).toBe('running')
  })

  it('asset_queued/started/completed の順でアセット状態が遷移する', () => {
    let state: SetupState = initialSetupState
    state = applySetupEvent(state, stream())
    state = applySetupEvent(state, assetEvent('asset_queued', 'chromium'))
    expect(state.assets.chromium).toEqual({ status: 'queued' })
    state = applySetupEvent(state, assetEvent('asset_download_started', 'chromium'))
    expect(state.assets.chromium).toEqual({ status: 'downloading' })
    state = applySetupEvent(state, assetEvent('asset_download_completed', 'chromium'))
    expect(state.assets.chromium).toEqual({ status: 'completed' })
  })

  it('asset_download_failed でエラーメッセージも保持する', () => {
    let state: SetupState = initialSetupState
    state = applySetupEvent(state, stream())
    state = applySetupEvent(state, failed('chromium', 'network down'))
    expect(state.assets.chromium).toEqual({ status: 'failed', error: 'network down' })
  })

  it('setup_completed（failed 無し）で phase が completed になる', () => {
    let state: SetupState = initialSetupState
    state = applySetupEvent(state, stream())
    state = applySetupEvent(state, setupCompleted(['chromium'], []))
    expect(state.phase).toBe('completed')
    expect(state.assets.chromium).toEqual({ status: 'completed' })
  })

  it('setup_completed（failed 有り）で phase が failed になり失敗アセットとエラーメッセージを保持する', () => {
    let state: SetupState = initialSetupState
    state = applySetupEvent(state, stream())
    state = applySetupEvent(state, failed('gguf:qwen3-asr-0.6b', 'network down'))
    state = applySetupEvent(state, setupCompleted(['chromium'], ['gguf:qwen3-asr-0.6b']))
    expect(state.phase).toBe('failed')
    expect(state.assets['gguf:qwen3-asr-0.6b']).toEqual({ status: 'failed', error: 'network down' })
    expect(state.assets.chromium).toEqual({ status: 'completed' })
  })

  it('既完了（asset_queued のみで download イベントが無い）アセットも setup_completed で completed に揃う', () => {
    // #948: is_ready()==true なアセットは asset_queued のみ発行され asset_download_*
    // を経ない。再起動直後の再チェックではこの経路になるため、setup_completed の
    // succeeded を正として backfill する必要がある。
    let state: SetupState = initialSetupState
    state = applySetupEvent(state, stream())
    state = applySetupEvent(state, assetEvent('asset_queued', 'ggml:kotoba-v2'))
    expect(state.assets['ggml:kotoba-v2']).toEqual({ status: 'queued' })
    state = applySetupEvent(state, setupCompleted(['ggml:kotoba-v2'], []))
    expect(state.assets['ggml:kotoba-v2']).toEqual({ status: 'completed' })
  })

  it('setup 語彙に無関係な husky イベントは state を変えない', () => {
    const withRunning = applySetupEvent(initialSetupState, stream())
    const infoEvent: DoggiesEnvelope = {
      ...BASE,
      event: 'info',
      level: 'info',
      payload: { message: 'unrelated husky log' },
    }
    const state = applySetupEvent(withRunning, infoEvent)
    expect(state).toEqual(withRunning)
  })
})

// #1573: 犬ごとのセットアップは別プロセスで走り、それぞれが自分の setup_completed を出す。
describe('combineSetupStates', () => {
  const running = (assets: SetupState['assets']): SetupState => ({ phase: 'running', assets })

  it('片方が完了しても、もう片方が走っている間は completed にしない', () => {
    const combined = combineSetupStates([
      { phase: 'completed', assets: { chromium: { status: 'completed' } } },
      running({ 'whisper.cpp:bin': { status: 'downloading' } }),
    ])
    expect(combined.phase).toBe('running')
    // 進捗表示が消えないよう、両方のアセットが見えていること。
    expect(Object.keys(combined.assets)).toEqual(['chromium', 'whisper.cpp:bin'])
  })

  it('全部完了して初めて completed になる', () => {
    const combined = combineSetupStates([
      { phase: 'completed', assets: { chromium: { status: 'completed' } } },
      { phase: 'completed', assets: { 'whisper.cpp:bin': { status: 'completed' } } },
    ])
    expect(combined.phase).toBe('completed')
  })

  it('1 つでも失敗していれば failed（成功で塗り潰さない）', () => {
    const combined = combineSetupStates([
      { phase: 'completed', assets: { chromium: { status: 'completed' } } },
      { phase: 'failed', assets: { 'whisper.cpp:bin': { status: 'failed', error: 'network down' } } },
    ])
    expect(combined.phase).toBe('failed')
    expect(combined.assets['whisper.cpp:bin']).toEqual({ status: 'failed', error: 'network down' })
  })

  it('どちらもまだ始まっていなければ idle', () => {
    expect(combineSetupStates([initialSetupState, initialSetupState])).toEqual(initialSetupState)
  })
})

describe('setup diagnostics', () => {
  it('unknown error は name/message だけを許可し、余分な property を保持しない', () => {
    const error = normalizeSetupError('process', {
      name: 'ShellError',
      message: 'stream decode failed',
      stack: 'STACK_SHOULD_NOT_APPEAR',
      env: { SAMPLE_TOKEN: 'ENV_SHOULD_NOT_APPEAR' },
      secret: 'SECRET_SHOULD_NOT_APPEAR',
      argv: ['ARGV_SHOULD_NOT_APPEAR'],
    })

    expect(error).toEqual({ source: 'process', name: 'ShellError', message: 'stream decode failed' })
    expect(JSON.stringify(error)).not.toContain('SHOULD_NOT_APPEAR')
  })

  it('string error と情報を持たない値を安全に正規化する', () => {
    expect(normalizeSetupError('spawn', 'binary not found')).toEqual({
      source: 'spawn',
      message: 'binary not found',
    })
    expect(normalizeSetupError('spawn', null)).toEqual({ source: 'spawn', message: 'Unknown setup error' })
  })

  it('failure は既存stateを保ってfailedにし、exitはphaseを変えない', () => {
    const running: SetupState = { phase: 'running', assets: { chromium: { status: 'completed' } } }
    const failedState = applySetupFailure(running, 'process', new Error('decode failed'))
    expect(failedState).toEqual({
      phase: 'failed',
      assets: { chromium: { status: 'completed' } },
      diagnostics: { error: { source: 'process', name: 'Error', message: 'decode failed' } },
    })

    const closedState = applySetupExit(running, { code: 0, signal: null })
    expect(closedState.phase).toBe('running')
    expect(closedState.diagnostics?.exit).toEqual({ code: 0, signal: null })
  })

  it('run別phase/error/exit/assetを共有用本文へ出力する', () => {
    const text = serializeSetupDiagnostics({
      shepherd: {
        phase: 'failed',
        assets: {
          'ggml:kotoba-v2': { status: 'completed' },
          chromium: { status: 'failed', error: 'network down' },
        },
        diagnostics: {
          error: { source: 'process', name: 'ShellError', message: 'invalid utf-8 sequence' },
          exit: { code: 1, signal: null },
        },
      },
    })

    expect(text).toContain('[shepherd]\nphase: failed')
    expect(text).toContain('error.source: process')
    expect(text).toContain('error.name: ShellError')
    expect(text).toContain('error.message: invalid utf-8 sequence')
    expect(text).toContain('exit.code: 1\nexit.signal: null')
    expect(text).toContain('- chromium: failed\n  error: network down')
    expect(text).not.toContain('[husky]')
  })
})

describe('依存パックの plugin のアセット（#59）', () => {
  it('plugin:<name>@<version> を名前と版に分ける', () => {
    expect(parsePluginAsset('plugin:duediligence@0.3.0')).toEqual({ name: 'duediligence', version: '0.3.0' })
    expect(parsePluginAsset('plugin:duediligence')).toEqual({ name: 'duediligence', version: null })
    expect(parsePluginAsset('gguf:qwen3-asr-0.6b')).toBeNull()
  })

  it('表示名は plugin だけ読みやすくする', () => {
    expect(assetLabel('plugin:duediligence@0.3.0')).toBe('duediligence 0.3.0')
    expect(assetLabel('gguf:qwen3-asr-0.6b')).toBe('gguf:qwen3-asr-0.6b')
  })

  it('入れ終えた plugin だけを拾う', () => {
    expect(
      installedPlugins({
        'gguf:qwen3-asr-0.6b': { status: 'completed' },
        'plugin:a@1.0.0': { status: 'completed' },
        'plugin:b@2.0.0': { status: 'failed', error: 'x' },
      }),
    ).toEqual([{ name: 'a', version: '1.0.0' }])
  })
})

describe('shepherdSetupPhase（#59: 依存パックの plugin の失敗で会議を止めない）', () => {
  const run = (assets: SetupState['assets'], extra: Partial<SetupState> = {}): SetupState => ({
    phase: 'failed',
    assets,
    ...extra,
  })

  it('モデルは入り plugin だけ失敗した run は completed（会議を始められる）', () => {
    const state = run({
      'gguf:qwen3-asr-0.6b': { status: 'completed' },
      'plugin:foo@1.0': { status: 'failed', error: 'pack_name_mismatch' },
      plugins: { status: 'failed', error: 'PermissionError' },
    })
    expect(shepherdSetupPhase(state)).toBe('completed')
  })

  it('モデルが失敗したら failed のまま', () => {
    const state = run({
      'gguf:qwen3-asr-0.6b': { status: 'failed', error: 'missing' },
      'plugin:foo@1.0': { status: 'failed' },
    })
    expect(shepherdSetupPhase(state)).toBe('failed')
  })

  it('plugin 以外のアセット（chromium）の失敗も従来どおり failed', () => {
    expect(shepherdSetupPhase(run({ chromium: { status: 'failed', error: 'network down' } }))).toBe('failed')
  })

  it('プロセス・spawn の失敗は、失敗したアセットが plugin だけでも failed', () => {
    const state = run(
      { 'plugin:foo@1.0': { status: 'failed' } },
      { diagnostics: { error: { source: 'process', message: 'boom' } } },
    )
    expect(shepherdSetupPhase(state)).toBe('failed')
  })

  it('failed 以外の phase はそのまま返す', () => {
    for (const phase of ['idle', 'running', 'completed'] as const) {
      expect(shepherdSetupPhase({ phase, assets: { 'plugin:foo@1.0': { status: 'failed' } } })).toBe(phase)
    }
  })

  it('アセットの種類の判定', () => {
    expect(isPackPluginAsset('plugin:foo@1.0')).toBe(true)
    expect(isPackPluginAsset('plugins')).toBe(true)
    expect(isPackPluginAsset('gguf:qwen3-asr-0.6b')).toBe(false)
    expect(isModelAsset('gguf:qwen3-asr-0.6b')).toBe(true)
    expect(isModelAsset('ggml:kotoba-v2')).toBe(true)
    expect(isModelAsset('plugin:gguf')).toBe(false)
    expect(isModelAsset('chromium')).toBe(false)
  })
})
