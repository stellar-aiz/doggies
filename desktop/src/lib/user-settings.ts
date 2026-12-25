import { UiError } from "@/lib/ui-message"
// ユーザー既定の設定を doggies CLI 経由で読み書きする one-shot adapter。
// renderer が settings.json を直接扱わず、Core の validation / schema guard / 観測語彙を再利用する。
// 起動と決着は spawnOneShot（#2455）に任せ、ここは argv と「どの envelope を結果とみなすか」だけを書く。

import type { DoggiesEnvelope } from './doggies'
import { spawnOneShot, type OneShotStep } from './doggies-oneshot'

export type LlmBackend = 'claude' | 'codex'

const LLM_BACKENDS: readonly string[] = ['claude', 'codex']

type SettingsValue = Extract<DoggiesEnvelope, { event: 'settings_value' }>['payload']

/** `settings get --json <key>` の settings_value を `read` で値に写す。`read` は throw せず `{ error }` を返す。 */
function getUserSetting<T>(repoRoot: string, key: string, read: (payload: SettingsValue) => Exclude<OneShotStep<T>, undefined>): Promise<T> {
  return spawnOneShot(
    repoRoot,
    ['settings', 'get', '--json', key],
    `doggies settings get closed without emitting ${key}`,
    (envelope) => (envelope.event === 'settings_value' && envelope.payload.key === key ? read(envelope.payload) : undefined),
  )
}

/** `settings set --json <key> <value>` が user 層へ同じ値を保存したと確かめられたときだけ resolve する。 */
function setUserSetting(repoRoot: string, key: string, value: string): Promise<void> {
  return spawnOneShot(
    repoRoot,
    ['settings', 'set', '--json', key, value],
    `doggies settings set closed without saving ${key}`,
    (envelope) =>
      envelope.event === 'settings_saved' &&
      envelope.payload.key === key &&
      envelope.payload.value === value &&
      envelope.payload.layer === 'user'
        ? { value: undefined }
        : undefined,
  )
}

export function getLlmBackend(repoRoot: string): Promise<LlmBackend | null> {
  return getUserSetting<LlmBackend | null>(repoRoot, 'llm.backend', ({ value }) => {
    if (value === null || LLM_BACKENDS.includes(value)) return { value: value as LlmBackend | null }
    return { error: new UiError("llm.backend に未対応の値が返されました: {{value0}}", { value0: value }) }
  })
}

export function setLlmBackend(repoRoot: string, backend: LlmBackend): Promise<void> {
  return setUserSetting(repoRoot, 'llm.backend', backend)
}

/** Claude の base URL とプロキシ（#242）。個人設定にだけ置く。検査は Core の `settings set` が行う。 */
export type ClaudeEndpointKey = 'llm.claude_base_url' | 'llm.claude_proxy'

export function getClaudeEndpoint(repoRoot: string, key: ClaudeEndpointKey): Promise<string | null> {
  return getUserSetting<string | null>(repoRoot, key, ({ value }) => ({ value: value || null }))
}

/** 空文字で削除する。 */
export function setClaudeEndpoint(repoRoot: string, key: ClaudeEndpointKey, value: string): Promise<void> {
  return setUserSetting(repoRoot, key, value)
}

export function setStageModel(repoRoot: string, backend: LlmBackend, stage: string, model: string) {
  return setUserSetting(repoRoot, ['llm', 'stage_models', backend, stage].join('.'), model)
}

const TRANSCRIPTION_MODEL_KEY = 'whisper.model'

/** 会議の言語ごとに、この PC の会議後の文字起こしでいま使われる手段（#3172。Core の `in_use`）。 */
export type TranscriptionInUse = {
  language: string
  /** 手段の id（例: `onnxruntime:haas-ja-v1.5-int8`、`doggies-speech`）。そろっている手段が無ければ null。 */
  recognizer: string | null
  /** モデルの名前。モデルを持たない手段（OS 内蔵の認識）は null。 */
  modelName: string | null
}

type InUseEntry = { language: string; recognizer: string | null; model_name: string | null }

const isInUseEntry = (entry: unknown): entry is InUseEntry => {
  if (typeof entry !== 'object' || entry === null) return false
  const { language, recognizer, model_name: modelName } = entry as Record<string, unknown>
  const nullableString = (value: unknown) => value === null || typeof value === 'string'
  return typeof language === 'string' && nullableString(recognizer) && nullableString(modelName)
}

export function getTranscriptionInUse(repoRoot: string): Promise<TranscriptionInUse[]> {
  return getUserSetting<TranscriptionInUse[]>(repoRoot, TRANSCRIPTION_MODEL_KEY, ({ in_use: inUse }) => {
    if (!Array.isArray(inUse) || !inUse.every(isInUseEntry)) {
      return { error: new Error('文字起こしの手段を読み取れませんでした') }
    }
    return { value: inUse.map((entry) => ({ language: entry.language, recognizer: entry.recognizer, modelName: entry.model_name })) }
  })
}

const DELAYED_KEY = 'shepherd.delayed_transcription_minutes'
export type DelayedTranscriptionSetting = { minutes: number; defaultOnMinutes: number; maxMinutes: number }

export function getDelayedTranscription(repoRoot: string): Promise<DelayedTranscriptionSetting> {
  return getUserSetting<DelayedTranscriptionSetting>(repoRoot, DELAYED_KEY, ({ value, default_on_minutes: initial, max_minutes: max }) => {
    const minutes = value !== null && /^\d+$/.test(value) ? Number(value) : NaN
    if (typeof initial !== 'number' || typeof max !== 'number' ||
        !Number.isInteger(initial) || !Number.isInteger(max) || initial < 1 || max < initial ||
        !Number.isInteger(minutes) || minutes < 0 || minutes > max) {
      return { error: new Error('遅延文字起こしの設定を読み取れませんでした') }
    }
    return { value: { minutes, defaultOnMinutes: initial, maxMinutes: max } }
  })
}

export function setDelayedTranscription(repoRoot: string, minutes: number): Promise<void> {
  return setUserSetting(repoRoot, DELAYED_KEY, String(minutes))
}
