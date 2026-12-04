// プロジェクトツリーの読み取り経路（#1656）。
// - listTree が失敗したとき、stderr の末尾を失敗の文に添える（AC-2）
// - listProjectDir が Rust の失敗の種類を区別して返す
// - 画面側の所要時間は決まった語と数だけを applog へ渡す（AC-11）
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { spawnMock, invokeMock, appendMock } = vi.hoisted(() => ({
  spawnMock: vi.fn(),
  invokeMock: vi.fn(),
  appendMock: vi.fn().mockResolvedValue(undefined),
}))
vi.mock('./doggies', () => ({ spawnDoggies: spawnMock }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: invokeMock }))
vi.mock('./app-log', () => ({ appendAppLog: appendMock }))

import { DirListError, listProjectDir, listTree, recordTreeTiming } from './tree'

type SpawnOptions = {
  args: string[]
  onStderrLine?: (line: string) => void
  onClose?: (r: { code: number | null; signal: number | null }) => void
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('listTree', () => {
  it('AC-2: 結果を出さずに終わったら、stderr の末尾の行を失敗の文に含める', async () => {
    spawnMock.mockImplementation(async (options: SpawnOptions) => {
      for (const line of ['line 1', '', 'line 2', 'line 3', 'line 4', 'line 5', 'Error: PermissionError: [WinError 5]']) {
        options.onStderrLine?.(line)
      }
      options.onClose?.({ code: 1, signal: null })
      return { kill: vi.fn(), terminate: vi.fn() }
    })
    const error = await listTree({ repoRoot: '/repo', projectDir: '/proj' }).catch((e: Error) => e)
    expect(error).toBeInstanceOf(Error)
    expect((error as Error).message).toBe(
      'doggies list-tree closed without emitting a result: line 2 / line 3 / line 4 / line 5 / Error: PermissionError: [WinError 5]'
    )
    expect(spawnMock.mock.calls[0][0].args).toEqual(['list-tree', '--json', '--', '/proj'])
  })

  it('tree_listed を受け取ればツリーを返す', async () => {
    const tree = [{ name: 'a', type: 'folder', children: [] }]
    spawnMock.mockImplementation(async (options: SpawnOptions & { onEvent: (e: unknown) => void }) => {
      options.onEvent({ event: 'tree_listed', payload: { tree } })
      options.onClose?.({ code: 0, signal: null })
      return { kill: vi.fn(), terminate: vi.fn() }
    })
    await expect(listTree({ repoRoot: '/repo', projectDir: '/proj' })).resolves.toEqual(tree)
  })
})

describe('listProjectDir', () => {
  it('Rust の list_project_dir に相対パスを渡す', async () => {
    invokeMock.mockResolvedValue({ entries: [{ name: 'a.md', type: 'file' }] })
    await expect(listProjectDir('/proj', '3_Work')).resolves.toEqual({ entries: [{ name: 'a.md', type: 'file' }] })
    expect(invokeMock).toHaveBeenCalledWith('list_project_dir', { projectDir: '/proj', relPath: '3_Work' })
  })

  it('失敗の種類を保ち、知らない失敗は ipc にする', async () => {
    invokeMock.mockRejectedValueOnce({ kind: 'outside_project', message: 'target is outside the project' })
    const error = await listProjectDir('/proj', 'link').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(DirListError)
    expect((error as DirListError).kind).toBe('outside_project')
    invokeMock.mockRejectedValueOnce('command list_project_dir not allowed')
    const unknown = await listProjectDir('/proj', '').catch((e: unknown) => e)
    expect((unknown as DirListError).kind).toBe('ipc')
    expect((unknown as DirListError).message).toContain('not allowed')
  })

  it('同時に流す列挙は 4 本まで', async () => {
    const releases: (() => void)[] = []
    invokeMock.mockImplementation(() => new Promise((r) => releases.push(() => r({ entries: [] }))))
    const all = Promise.all(Array.from({ length: 6 }, (_, i) => listProjectDir('/proj', `d${i}`)))
    await Promise.resolve()
    await Promise.resolve()
    expect(invokeMock).toHaveBeenCalledTimes(4)
    while (releases.length) {
      releases.shift()!()
      await new Promise((r) => setTimeout(r, 0))
    }
    await all
    expect(invokeMock).toHaveBeenCalledTimes(6)
  })
})

describe('recordTreeTiming', () => {
  it('project_file の 1 行として決まった語と整数の所要時間だけを送る', () => {
    recordTreeTiming({ action: 'render', outcome: 'ready', elapsed_ms: 12.6, entries: 3 })
    expect(appendMock).toHaveBeenCalledWith('project_file {"action":"render","outcome":"ready","elapsed_ms":13,"entries":3}')
  })
})
