// 各犬 stage が実際に使う AI モデルの取得ラッパー（#1259・表示専用）。
//
// projects.ts と同じ「1 イベントで resolve する Promise アダプタ」パターンで
// `doggies models list --json` を叩く。モデル構成は 1 セッション中変わらない（persona
// frontmatter + settings.json 由来）ため、getCoreVersion と同様にメモ化して、
// ヘッダーを開き直すたびにサブプロセスを再起動しない。失敗時はキャッシュを残さず再試行可能にする。

import type { DoggiesModelEntry } from './doggies'
import { spawnDoggies } from './doggies'

export type { DoggiesModelEntry } from './doggies'

function runModels(repoRoot: string, projectDir?: string): Promise<DoggiesModelEntry[]> {
  const args = ['models', 'list', '--json', ...(projectDir ? [projectDir] : [])]
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot,
      args,
      onEvent: (envelope) => {
        if (envelope.event === 'models_listed') resolve(envelope.payload.models)
        else if (envelope.event === 'error') fail(new Error(envelope.payload.message))
      },
      onClose: () => reject(new Error('doggies models list closed without emitting a result')),
      onError: fail,
    }).catch(fail)
  })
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
