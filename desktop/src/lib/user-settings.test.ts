import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as doggies from './doggies'
import type { DoggiesEnvelope, SpawnDoggiesOptions } from './doggies'
import {
  getLlmBackend,
  setLlmBackend,
  getTranscriptionInUse,
  getDelayedTranscription,
  setDelayedTranscription,
} from './user-settings'

// `doggies settings get --json whisper.model` の本物の出力（標準モデル がそろった PC、#3172）。
// tests/commands/test_project_settings.py が、Core が今もこれと同じ payload を出すことを確かめる。
import inUseFixture from './user-settings.in-use.fixture.json'

const options = () => vi.mocked(doggies.spawnDoggies).mock.calls.at(-1)?.[0] as SpawnDoggiesOptions

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(doggies, 'spawnDoggies').mockResolvedValue({} as never)
})

describe('遅延文字起こしのuser設定', () => {
  it('分数とCoreの初期値・上限を取得する', async () => {
    const promise = getDelayedTranscription('/repo')
    options().onEvent({ event: 'settings_value', ts: '', level: 'info', stage: null,
      payload: { key: 'shepherd.delayed_transcription_minutes', value: '8', default_on_minutes: 8, max_minutes: 60 } })
    await expect(promise).resolves.toEqual({ minutes: 8, defaultOnMinutes: 8, maxMinutes: 60 })
  })

  it('古いCoreの応答を仮の値で補わない', async () => {
    const promise = getDelayedTranscription('/repo')
    options().onEvent({ event: 'settings_value', ts: '', level: 'info', stage: null,
      payload: { key: 'shepherd.delayed_transcription_minutes', value: '8' } })
    await expect(promise).rejects.toThrow('読み取れませんでした')
  })

  it('user層に同じ値を保存した応答を確認する', async () => {
    const promise = setDelayedTranscription('/repo', 0)
    expect(options().args).toEqual(['settings', 'set', '--json', 'shepherd.delayed_transcription_minutes', '0'])
    options().onEvent({ event: 'settings_saved', ts: '', level: 'info', stage: null,
      payload: { key: 'shepherd.delayed_transcription_minutes', value: '0', layer: 'user', path: '/fixture/settings.json' } })
    await expect(promise).resolves.toBeUndefined()
  })
})

describe('user llm.backend adapter', () => {
  it('user setting を正しい argv で読み、null も保持する', async () => {
    const promise = getLlmBackend('/repo')
    expect(options().args).toEqual(['settings', 'get', '--json', 'llm.backend'])
    options().onEvent({ event: 'settings_value', ts: '', level: 'info', stage: null, payload: { key: 'llm.backend', value: null } })
    await expect(promise).resolves.toBeNull()
  })

  it.each(['claude', 'codex'] as const)('%s を user layer へ保存する', async (backend) => {
    const promise = setLlmBackend('/repo', backend)
    expect(options().args).toEqual(['settings', 'set', '--json', 'llm.backend', backend])
    options().onEvent({
      event: 'settings_saved', ts: '', level: 'info', stage: null,
      payload: { key: 'llm.backend', value: backend, layer: 'user', path: '/home/settings.json' },
    })
    await expect(promise).resolves.toBeUndefined()
  })

  it('保存せずに閉じたら reject する', async () => {
    const save = setLlmBackend('/repo', 'claude')
    options().onClose?.({ code: 1, signal: null })
    await expect(save).rejects.toThrow('without saving')
  })

  it('error event と結果なし close を reject する', async () => {
    const errorPromise = getLlmBackend('/repo')
    options().onEvent({ event: 'error', ts: '', level: 'error', stage: null, payload: { message: 'broken' } } as DoggiesEnvelope)
    await expect(errorPromise).rejects.toThrow('broken')

    const closePromise = getLlmBackend('/repo')
    options().onClose?.({ code: 0, signal: null })
    await expect(closePromise).rejects.toThrow('closed without emitting')
  })

  it('未知値や一致しない saved envelope を成功扱いしない', async () => {
    const unknown = getLlmBackend('/repo')
    options().onEvent({ event: 'settings_value', ts: '', level: 'info', stage: null, payload: { key: 'llm.backend', value: 'other' } })
    await expect(unknown).rejects.toThrow('未対応の値')

    const mismatched = setLlmBackend('/repo', 'codex')
    options().onEvent({
      event: 'settings_saved', ts: '', level: 'info', stage: null,
      payload: { key: 'llm.backend', value: 'claude', layer: 'user', path: '/home/settings.json' },
    })
    options().onClose?.({ code: 0, signal: null })
    await expect(mismatched).rejects.toThrow('without saving')
  })
})

describe('user whisper.model adapter（#3172）', () => {
  it('会議の言語ごとに、いま使われる手段（in_use）を読む', async () => {
    const promise = getTranscriptionInUse('/repo')
    expect(options().args).toEqual(['settings', 'get', '--json', 'whisper.model'])
    options().onEvent({ event: 'settings_value', ts: '', level: 'info', stage: null,
      payload: { key: 'whisper.model', value: 'kotoba-v2', in_use: [
        { language: 'ja', recognizer: 'doggies-speech', model_name: null },
        { language: 'en', recognizer: null, model_name: null },
      ] } })
    await expect(promise).resolves.toEqual([
      { language: 'ja', recognizer: 'doggies-speech', modelName: null },
      { language: 'en', recognizer: null, modelName: null },
    ])
  })

  it('本物の Core の応答（Python 側のテストが同じ内容を出すことを固定している）をそのまま読める', async () => {
    const promise = getTranscriptionInUse('/repo')
    options().onEvent(inUseFixture as DoggiesEnvelope)
    await expect(promise).resolves.toEqual([
      { language: 'ja', recognizer: 'onnxruntime:haas-ja-v1.5-int8', modelName: 'Haas-ja v1.5 INT8' },
      { language: 'en', recognizer: 'onnxruntime:parakeet-tdt-0.6b-v2-int8', modelName: 'Parakeet TDT 0.6B v2 INT8' },
    ])
  })

  it('in_use の無い応答（古い Core）は読めないとして扱う', async () => {
    const promise = getTranscriptionInUse('/repo')
    options().onEvent({ event: 'settings_value', ts: '', level: 'info', stage: null,
      payload: { key: 'whisper.model', value: 'kotoba-v2' } })
    await expect(promise).rejects.toThrow('読み取れませんでした')
  })
})
