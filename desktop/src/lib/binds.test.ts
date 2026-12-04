import { describe, expect, it } from 'vitest'
import { approveBindArgs, parseBindResolution } from './binds'

describe('approveBindArgs', () => {
  it('ダイアログの後の承認は --yes 付きで spawn する（#2659 AC-8。CLI は TTY 暗黙に書かない）', () => {
    expect(approveBindArgs('/p', '~/.doggies/repos/github.com/org/a')).toEqual([
      'project', 'bind', 'approve', '--yes', '/p', '~/.doggies/repos/github.com/org/a',
    ])
  })
})

describe('parseBindResolution', () => {
  it('binds_listed の payload を読む', () => {
    const res = parseBindResolution({
      project_dir: '/p',
      opened: ['/h/.doggies/repos/github.com/org/a'],
      pending: ['~/.doggies/repos/github.com/org/b'],
      pending_resolved: ['/h/.doggies/repos/github.com/org/b'],
      refused: [{ path: '/tmp/x', reason: 'outside_managed_repos' }],
      warnings: ['w'],
    })
    expect(res).toEqual({
      projectDir: '/p',
      opened: ['/h/.doggies/repos/github.com/org/a'],
      pending: ['~/.doggies/repos/github.com/org/b'],
      pendingResolved: ['/h/.doggies/repos/github.com/org/b'],
      refused: [{ path: '/tmp/x', reason: 'outside_managed_repos' }],
      warnings: ['w'],
    })
  })

  it('崩れた payload は空として扱う', () => {
    expect(parseBindResolution(null).pending).toEqual([])
    expect(parseBindResolution({ pending: [1, 'ok'], refused: ['x'] })).toEqual({
      projectDir: '', opened: [], pending: ['ok'], pendingResolved: [], refused: [], warnings: [],
    })
  })
})
