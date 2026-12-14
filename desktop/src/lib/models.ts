// 各犬 stage が実際に使う AI モデルの取得ラッパー（#1259・表示専用）。
//
// ヘッダー用の一覧は設定変更通知で破棄する。編集画面は接続先を明示して都度取得する。

import type { DoggiesModelEntry } from './doggies'
import { spawnOneShot } from './doggies-oneshot'
import type { LlmBackend } from './user-settings'

export type { DoggiesModelEntry } from './doggies'

function runModels(repoRoot: string, projectDir?: string, backend?: LlmBackend): Promise<DoggiesModelEntry[]> {
  const args = ['models', 'list', '--json']
  if (backend) args.push('--backend', backend)
  if (projectDir) args.push(projectDir)
  return spawnOneShot<DoggiesModelEntry[]>(repoRoot, args,
    'doggies models list closed without emitting a result',
    e => e.event === 'models_listed' ? { value: e.payload.models } : undefined)
}

// 編集先は個人の既定と異なるため、ヘッダー用キャッシュと分ける。
export function listStageModels(root: string, backend: LlmBackend) {
  return runModels(root, undefined, backend)
}

export function availableModels(root: string, backend: LlmBackend) {
  return spawnOneShot<string[]>(root, ['models', 'available', '--backend', backend, '--json'],
    '候補を取得できませんでした', e => e.event === 'models_available' ? { value: e.payload.models } : undefined)
}

let generation = 0
let cachedModels: { generation: number; promise: Promise<DoggiesModelEntry[]> } | null = null
const invalidationSubscribers = new Set<() => void>()

/** 全犬 stage の実効モデル一覧を取得する（メモ化）。 */
export function getModels(repoRoot: string, projectDir?: string): Promise<DoggiesModelEntry[]> {
  if (!cachedModels || cachedModels.generation !== generation) {
    const requestGeneration = generation
    const promise = runModels(repoRoot, projectDir).catch((e: unknown) => {
      if (cachedModels?.generation === requestGeneration && cachedModels.promise === promise) cachedModels = null
      throw e
    })
    cachedModels = { generation: requestGeneration, promise }
  }
  return cachedModels.promise
}

/** provider 変更後にモデル一覧を世代交代し、購読中の表示へ再取得を依頼する。 */
export function invalidateModels(): void {
  generation += 1
  cachedModels = null
  for (const subscriber of invalidationSubscribers) subscriber()
}

/** Tauri event は App が一度だけ受け、各表示には process-local な通知だけを配る。 */
export function subscribeModelsInvalidation(subscriber: () => void): () => void {
  invalidationSubscribers.add(subscriber)
  return () => invalidationSubscribers.delete(subscriber)
}

/** テスト専用: メモ化キャッシュをリセットする。 */
export const __testing = {
  resetModelsCache: () => {
    cachedModels = null
    generation = 0
    invalidationSubscribers.clear()
  },
}
