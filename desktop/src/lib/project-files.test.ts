import { describe, expect, it, vi } from 'vitest'

vi.mock('./tree', () => {
  class DirListError extends Error {
    readonly kind: string
    constructor(kind: string, message: string) { super(message); this.kind = kind }
  }
  return { listTree: vi.fn(), listProjectDir: vi.fn(), DirListError }
})
import { DirListError, listProjectDir, listTree, type DirEntry } from './tree'
import { findMinutesByName, listMinutes, minutesDirView } from './project-files'

const ROOT = '1_Communication/Minutes'

/** 議事録のファイル（プロジェクト相対）の集合から、listProjectDir の代役を作る。 */
function fakeDirs(files: string[], failing: Record<string, string> = {}) {
  vi.mocked(listProjectDir).mockImplementation(async (_dir: string, rel: string) => {
    if (failing[rel]) throw new DirListError(failing[rel] as never, `cannot list ${rel}`)
    const prefix = `${rel}/`
    const below = files.filter((f) => f.startsWith(prefix)).map((f) => f.slice(prefix.length))
    if (below.length === 0) throw new DirListError('missing' as never, `missing ${rel}`)
    const entries = new Map<string, DirEntry>()
    for (const rest of below) {
      const [head, ...tail] = rest.split('/')
      entries.set(head, { name: head, type: tail.length ? 'folder' : 'file' })
    }
    return { entries: [...entries.values()] }
  })
}

it('lists visible archives by filename while keeping their real paths', async () => {
  vi.mocked(listTree).mockResolvedValue([{ name: '1_Communication', type: 'folder', children: [
    { name: 'Minutes', type: 'folder', children: [
      { name: '20261101_current.md', type: 'file' },
      { name: '202610', type: 'folder', children: [{ name: '20261020_month.md', type: 'file' }] },
      { name: '2026', type: 'folder', children: [{ name: '202610', type: 'folder', children: [{ name: '20261010_year.md', type: 'file' }] }] },
      { name: '.hidden', type: 'folder', children: [{ name: '20261201_hidden.md', type: 'file' }] },
      { name: 'note.pdf', type: 'file' },
    ] },
  ] }])
  expect(await listMinutes({ repoRoot: '/repo', projectDir: '/project' })).toEqual([
    { name: '20261101_current.md', relPath: '1_Communication/Minutes/20261101_current.md' },
    { name: '20261020_month.md', relPath: '1_Communication/Minutes/202610/20261020_month.md' },
    { name: '20261010_year.md', relPath: '1_Communication/Minutes/2026/202610/20261010_year.md' },
  ])
})

it('lists INDEX.md as minutes at the root and in archive folders (Issue #35)', async () => {
  vi.mocked(listTree).mockResolvedValue([{ name: '1_Communication', type: 'folder', children: [
    { name: 'Minutes', type: 'folder', children: [
      { name: 'INDEX.md', type: 'file' },
      { name: '20261101_current.md', type: 'file' },
      { name: '202610', type: 'folder', children: [{ name: 'INDEX.md', type: 'file' }] },
    ] },
  ] }])
  expect(await listMinutes({ repoRoot: '/repo', projectDir: '/project' })).toEqual([
    { name: 'INDEX.md', relPath: '1_Communication/Minutes/202610/INDEX.md' },
    { name: 'INDEX.md', relPath: '1_Communication/Minutes/INDEX.md' },
    { name: '20261101_current.md', relPath: '1_Communication/Minutes/20261101_current.md' },
  ])
})

it('shows one folder level newest first, keeps INDEX.md and hides other files (#3636, Issue #35)', () => {
  const view = minutesDirView(ROOT, [
    { name: '202610', type: 'folder' },
    { name: '2025', type: 'folder' },
    { name: '202611', type: 'folder' },
    { name: '.sync', type: 'folder' },
    { name: 'INDEX.md', type: 'file' },
    { name: '20261130_b.md', type: 'file' },
    { name: '20261201_a.md', type: 'file' },
    { name: 'memo.pdf', type: 'file' },
  ])
  expect(view).toEqual({
    folders: [`${ROOT}/202611`, `${ROOT}/202610`, `${ROOT}/2025`],
    minutes: [
      { name: 'INDEX.md', relPath: `${ROOT}/INDEX.md` },
      { name: '20261201_a.md', relPath: `${ROOT}/20261201_a.md` },
      { name: '20261130_b.md', relPath: `${ROOT}/20261130_b.md` },
    ],
  })
  // doggies の目次は `.doggies/index/` の下だけ。どの階層の INDEX.md もただの議事録として並べる。
  expect(minutesDirView(`${ROOT}/202610`, [{ name: 'INDEX.md', type: 'file' }]).minutes).toEqual([
    { name: 'INDEX.md', relPath: `${ROOT}/202610/INDEX.md` },
  ])
})

describe('findMinutesByName (#3636)', () => {
  it('finds a moved minutes file in month and year folders', async () => {
    fakeDirs([`${ROOT}/202611/20261130_F.md`, `${ROOT}/202611/20261129_G.md`, `${ROOT}/2025/202512/20251201_H.md`])
    expect(await findMinutesByName('/p', '20261130_F.md')).toEqual([
      { name: '20261130_F.md', relPath: `${ROOT}/202611/20261130_F.md` },
    ])
    expect(await findMinutesByName('/p', '20251201_H.md')).toEqual([
      { name: '20251201_H.md', relPath: `${ROOT}/2025/202512/20251201_H.md` },
    ])
    // 探すのは Minutes の中だけ。
    expect(vi.mocked(listProjectDir).mock.calls.every(([, rel]) => rel.startsWith(ROOT))).toBe(true)
  })

  it('returns every same-named candidate, and none when the file is gone', async () => {
    fakeDirs([`${ROOT}/202611/F.md`, `${ROOT}/2026/202611/F.md`, `${ROOT}/X.md`])
    expect((await findMinutesByName('/p', 'F.md')).map((e) => e.relPath)).toEqual([`${ROOT}/202611/F.md`, `${ROOT}/2026/202611/F.md`])
    expect(await findMinutesByName('/p', 'gone.md')).toEqual([])
  })

  it('treats a missing Minutes folder as no candidates', async () => {
    fakeDirs([])
    expect(await findMinutesByName('/p', 'F.md')).toEqual([])
  })

  it('fails instead of guessing when a folder cannot be read', async () => {
    fakeDirs([`${ROOT}/202611/F.md`, `${ROOT}/202610/F.md`], { [`${ROOT}/202610`]: 'read' })
    await expect(findMinutesByName('/p', 'F.md')).rejects.toMatchObject({ kind: 'read' })
  })
})
