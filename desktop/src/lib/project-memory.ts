// 共有メモリ（`.doggies/memories/`）を利用者が確かめて直す経路（#3079）。
//
// 犬と同じ保存処理（版の照合・ロック・RunLog）を通すため、汎用のファイル読み書き
// （read_project_file_for_edit / write_project_file）は使わず、host 専用の
// `doggies tool memory --origin desktop` を project を cwd にして 1 操作ずつ起動する。
// 記憶の path は一覧と操作の鍵にだけ使い、画面には出さない（#2537 の隠し方を保つ）。

import { spawnOneShot } from './doggies-oneshot'
import type { ProjectMemoryResult } from './doggies'

export type ProjectMemoryEntry = { path: string; description: string; updatedAt: string }

export type ProjectMemoryRequest =
  | { command: 'list'; detail: true; limit: number; cursor?: string }
  | { command: 'read'; path: string }
  | { command: 'write'; path: string; expected: string; text: string }
  | { command: 'delete'; path: string; expected: string }

/** 保存処理が拒んだ操作。`reason` は service の理由名（`conflict` / `busy` / `migration_required` 等）。 */
export class ProjectMemoryError extends Error {
  readonly reason: string
  constructor(reason: string) {
    super(reason)
    this.reason = reason
  }
}

/** 1 操作を 1 回の起動で行う。拒否も `memory_result`（ok=false）で返るので、ここでは reject しない。 */
export function runProjectMemory(repoRoot: string, projectDir: string, request: ProjectMemoryRequest): Promise<ProjectMemoryResult> {
  return spawnOneShot(
    repoRoot,
    ['tool', 'memory', '--origin', 'desktop'],
    'doggies tool memory closed without emitting memory_result',
    (envelope) => (envelope.event === 'memory_result' ? { value: envelope.payload } : undefined),
    { stdinLine: JSON.stringify(request), cwd: projectDir },
  )
}

async function operate(repoRoot: string, projectDir: string, request: ProjectMemoryRequest): Promise<ProjectMemoryResult> {
  const result = await runProjectMemory(repoRoot, projectDir, request)
  if (!result.ok) throw new ProjectMemoryError(result.reason ?? 'missing_reason')
  return result
}

/** 全件の説明と更新日時。ページを辿って並び順（path 順）のまま返す。 */
export async function listProjectMemories(repoRoot: string, projectDir: string): Promise<ProjectMemoryEntry[]> {
  const entries: ProjectMemoryEntry[] = []
  let cursor: string | undefined
  do {
    const page = await operate(repoRoot, projectDir, { command: 'list', detail: true, limit: 40, ...(cursor ? { cursor } : {}) })
    for (const entry of page.entries ?? []) entries.push({ path: entry.path, description: entry.description, updatedAt: entry.updated_at })
    cursor = page.next_cursor ?? undefined
  } while (cursor)
  return entries
}

/** 本文と版。消えていたら version は `missing`。 */
export async function readProjectMemory(repoRoot: string, projectDir: string, path: string): Promise<{ text: string; version: string }> {
  const result = await operate(repoRoot, projectDir, { command: 'read', path })
  return { text: result.text ?? '', version: result.version ?? 'missing' }
}

/** 読んだ版（expected）のままなら書き換え、新しい版を返す。 */
export async function writeProjectMemory(repoRoot: string, projectDir: string, path: string, expected: string, text: string): Promise<string> {
  const result = await operate(repoRoot, projectDir, { command: 'write', path, expected, text })
  return result.version ?? expected
}

/** 読んだ版（expected）のままなら消す。復元履歴は残らない。 */
export async function deleteProjectMemory(repoRoot: string, projectDir: string, path: string, expected: string): Promise<void> {
  await operate(repoRoot, projectDir, { command: 'delete', path, expected })
}
