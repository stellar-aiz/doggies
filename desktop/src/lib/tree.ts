// プロジェクトツリーの読み取り経路（#1020・#1656）。
//
// - `listProjectDir`: 右ペインの通常表示。1 フォルダの直下だけを Rust（`fsread::list_project_dir`）で
//   列挙する。初回はルート、展開したときにそのフォルダを読む（#1656）。
// - `listTree`: `doggies list-tree` による全体の列挙。検索・「すべて開く」と、議事録・作業など
//   全体を読む他の利用者が使う。`tree_listed` の 1 イベントだけを受け取って Promise で返す。
//
// どちらも project の外を指すリンクを返さない（Rust 側と list_tree.py の両方で同じ境界）。

import { invoke } from '@tauri-apps/api/core'
import { appendAppLog } from './app-log'
import { spawnDoggies, type DoggiesTreeNode } from './doggies'

export type TreeNode = DoggiesTreeNode

export type DirEntry = { name: string; type: 'folder' | 'file' }
/** 直下の全件。フォルダ→ファイル、名前の大小無視の昇順に並んでいる。 */
export type DirListing = { entries: DirEntry[] }

/** Rust の `FileFailure.kind`。画面と applog はこの語で失敗を区別する。 */
export type DirListFailureKind = 'path' | 'missing' | 'not_directory' | 'outside_project' | 'read' | 'ipc'

export class DirListError extends Error {
  readonly kind: DirListFailureKind
  constructor(kind: DirListFailureKind, message: string) {
    super(message)
    this.kind = kind
  }
}

const KINDS: readonly DirListFailureKind[] = ['path', 'missing', 'not_directory', 'outside_project', 'read']

// 「すべて開く」で多数のフォルダを一度に開いても、列挙を同時に流しすぎない。
const MAX_CONCURRENT_LISTS = 4
let running = 0
const waiting: (() => void)[] = []

async function withListSlot<T>(task: () => Promise<T>): Promise<T> {
  // 空きが無ければ、終わった要求から枠をそのまま受け取る（間に別の要求が割り込まない）。
  if (running >= MAX_CONCURRENT_LISTS) await new Promise<void>((resolve) => waiting.push(resolve))
  else running += 1
  try {
    return await task()
  } finally {
    const next = waiting.shift()
    if (next) next()
    else running -= 1
  }
}

/** `relPath`（project からの相対。ルートは空文字）の直下を列挙する。 */
export function listProjectDir(projectDir: string, relPath: string): Promise<DirListing> {
  return withListSlot(async () => {
    try {
      return await invoke<DirListing>('list_project_dir', { projectDir, relPath })
    } catch (error) {
      const failure = error as { kind?: unknown; message?: unknown } | null
      const kind = KINDS.find((k) => k === failure?.kind) ?? 'ipc'
      const message = typeof failure?.message === 'string' ? failure.message : String(error)
      throw new DirListError(kind, message)
    }
  })
}

// 失敗表示に添える stderr の末尾の行数（#1656 AC-2）。全文は applog に残っている。
const STDERR_TAIL_LINES = 5

export interface ListTreeOptions {
  repoRoot: string
  projectDir: string
}

export function listTree(options: ListTreeOptions): Promise<TreeNode[]> {
  // Promise は一度 settle すると以降の resolve/reject を無視する（ECMAScript 仕様）ため、
  // tree_listed で resolve 済みの後に onClose/onError/catch が reject を呼んでも無害。
  return new Promise((resolve, reject) => {
    const stderr: string[] = []
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      // ユーザーが選んだ任意パスなので `--` より前に flag を確定させ、`-` 始まりの
      // パスが click に option として誤認されないようにする（argument injection 対策）。
      args: ['list-tree', '--json', '--', options.projectDir],
      onEvent: (envelope) => {
        if (envelope.event === 'tree_listed') resolve(envelope.payload.tree)
      },
      onStderrLine: (line) => {
        if (!line.trim()) return
        stderr.push(line)
        if (stderr.length > STDERR_TAIL_LINES) stderr.shift()
      },
      onClose: () => {
        const tail = stderr.length ? `: ${stderr.join(' / ')}` : ''
        reject(new Error(`doggies list-tree closed without emitting a result${tail}`))
      },
      onError: fail,
    }).catch(fail)
  })
}

/**
 * 画面側の所要時間を applog に残す（#1656）。Rust の `app_log_write` が決まった語と数だけを
 * `project_file action=<render|full_list> ... entry=desktop_tree` の 1 行にする。名前は渡さない。
 */
export function recordTreeTiming(fields: {
  action: 'render' | 'full_list'
  outcome: 'ready' | 'failed' | 'stale'
  elapsed_ms: number
  entries?: number
  kind?: DirListFailureKind | 'cli'
}): void {
  try {
    void appendAppLog(`project_file ${JSON.stringify({ ...fields, elapsed_ms: Math.max(0, Math.round(fields.elapsed_ms)) })}`).catch(() => {})
  } catch { /* 記録の失敗で表示を止めない。 */ }
}
