import { beforeEach, expect, it, vi } from 'vitest'

vi.mock('./tree', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./tree')>()),
  listProjectDir: vi.fn(),
}))
import { DirListError, listProjectDir } from './tree'
import { findMinutesByName, MinutesSearchIncompleteError } from './project-files'

const ROOT = '1_Communication/Minutes'
type Entry = { name: string; type: 'folder' | 'file' }

function fakeFs(dirs: Record<string, Entry[]>) {
  vi.mocked(listProjectDir).mockImplementation(async (_project: string, rel: string) => {
    const entries = dirs[rel]
    if (!entries) throw new DirListError('missing', rel)
    return { entries }
  })
}

beforeEach(() => {
  vi.mocked(listProjectDir).mockReset()
})

it('returns every match within the depth limit', async () => {
  fakeFs({
    [ROOT]: [{ name: '2026', type: 'folder' }, { name: 'a.md', type: 'file' }],
    [`${ROOT}/2026`]: [{ name: 'a.md', type: 'file' }],
  })
  expect((await findMinutesByName('/p', 'a.md')).map((e) => e.relPath)).toEqual([`${ROOT}/a.md`, `${ROOT}/2026/a.md`])
})

it('throws instead of reporting a unique match when a deeper folder is left unread', async () => {
  // 一致 1 件は浅い位置、2 件目は上限の深さの外にある。
  fakeFs({
    [ROOT]: [{ name: 'a.md', type: 'file' }, { name: 'd1', type: 'folder' }],
    [`${ROOT}/d1`]: [{ name: 'd2', type: 'folder' }],
    [`${ROOT}/d1/d2`]: [{ name: 'd3', type: 'folder' }],
    [`${ROOT}/d1/d2/d3`]: [{ name: 'd4', type: 'folder' }],
    [`${ROOT}/d1/d2/d3/d4`]: [{ name: 'a.md', type: 'file' }],
  })
  await expect(findMinutesByName('/p', 'a.md')).rejects.toBeInstanceOf(MinutesSearchIncompleteError)
})

it('terminates with an incomplete error on a directory cycle', async () => {
  // project 内へのリンクが祖先を指す: Rust は folder として返し続ける。
  vi.mocked(listProjectDir).mockImplementation(async () => ({
    entries: [{ name: 'loop', type: 'folder' }, { name: 'a.md', type: 'file' }],
  }))
  await expect(findMinutesByName('/p', 'a.md')).rejects.toBeInstanceOf(MinutesSearchIncompleteError)
  expect(vi.mocked(listProjectDir).mock.calls.length).toBeLessThanOrEqual(200)
})

it('throws when the folder count limit is hit by a wide tree', async () => {
  const wide = Array.from({ length: 150 }, (_, i) => ({ name: `f${i}`, type: 'folder' as const }))
  vi.mocked(listProjectDir).mockImplementation(async (_p: string, rel: string) => ({
    entries: rel.split('/').length <= 3 ? wide : [],
  }))
  await expect(findMinutesByName('/p', 'a.md')).rejects.toBeInstanceOf(MinutesSearchIncompleteError)
})

it('returns no candidates when the minutes root is missing, but throws for a missing nested folder', async () => {
  fakeFs({})
  expect(await findMinutesByName('/p', 'a.md')).toEqual([])
  fakeFs({ [ROOT]: [{ name: 'gone', type: 'folder' }] })
  await expect(findMinutesByName('/p', 'a.md')).rejects.toBeInstanceOf(DirListError)
})
