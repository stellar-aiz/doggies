import { describe, expect, it, vi } from 'vitest'
import {
  applyRestructure,
  importProject,
  createProject,
  listProjects,
  planRestructure,
  relinkProject,
  removeProject,
} from './projects'
import type { ProjectEntry, RestructureItem, RestructureUnclassified } from './projects'
import * as doggies from './doggies'
import type { DoggiesEnvelope } from './doggies'
vi.mock('./project-settings', () => ({ getProjectSetting: vi.fn().mockResolvedValue('codex') }))

/** spawnDoggies を差し替え、渡した envelope を順に onEvent へ流す。
 * 整理（--restructure）は projects_listed の前に別イベントを流すので配列も受ける（#1932）。 */
function emit(envelopes: DoggiesEnvelope | DoggiesEnvelope[]) {
  const list = Array.isArray(envelopes) ? envelopes : [envelopes]
  vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
    for (const envelope of list) options.onEvent(envelope)
    return {} as never
  })
}

const listed = (projects: ProjectEntry[]): DoggiesEnvelope => ({
  event: 'projects_listed',
  ts: '2026-01-01T00:00:00.000',
  level: 'info',
  stage: null,
  payload: { projects },
})

describe('listProjects', () => {
  it('project list の projects_listed を resolve する（org_root を渡さない）', async () => {
    emit(listed([{ name: 'client_a', path: '/reg/client_a' }]))

    const result = await listProjects('/repo')

    expect(result).toEqual([{ name: 'client_a', path: '/reg/client_a' }])
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ repoRoot: '/repo', args: ['project', 'list', '--json'] })
    )
    expect(vi.mocked(doggies.spawnDoggies).mock.calls[0][0].secretCapabilities).toEqual([])
  })

  it('projects_listed を出さずに close した場合は reject する', async () => {
    vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
      options.onClose?.({ code: 0, signal: null })
      return {} as never
    })
    await expect(listProjects('/repo')).rejects.toThrow('closed without emitting a result')
  })

  it('spawn 自体が失敗した場合（Promise reject）も reject する', async () => {
    vi.spyOn(doggies, 'spawnDoggies').mockRejectedValue(new Error('spawn failed'))
    await expect(listProjects('/repo')).rejects.toThrow('spawn failed')
  })

  it('onError 経由のエラーも reject する', async () => {
    vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
      options.onError?.(new Error('process error'))
      return {} as never
    })
    await expect(listProjects('/repo')).rejects.toThrow('process error')
  })
})

describe('importProject', () => {
  it('project import を叩き、保存後の全件を resolve する（パスは -- の後ろ・#1317）', async () => {
    emit(listed([{ name: 'client_a', path: '/reg/client_a' }]))

    const result = await importProject('/repo', '/reg/client_a')

    expect(result).toEqual([{ name: 'client_a', path: '/reg/client_a' }])
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ args: ['project', 'import', '--json', '--ensure', '--', '/reg/client_a'] })
    )
  })

  it('CLI の error イベント（存在しないパス等）は message を投げて reject する', async () => {
    emit({
      event: 'error',
      ts: '2026-01-01T00:00:00.000',
      level: 'error',
      stage: null,
      payload: { message: 'パスが存在しません: /nope' },
    })
    await expect(importProject('/repo', '/nope')).rejects.toThrow('パスが存在しません: /nope')
  })

  it('orgId 指定時は --org-id を -- より前に渡す（#1229）', async () => {
    emit(listed([{ name: 'client_a', path: '/reg/client_a', org_id: 'acme' }]))
    await importProject('/repo', '/reg/client_a', 'acme')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        args: ['project', 'import', '--json', '--ensure', '--org-id', 'acme', '--', '/reg/client_a'],
      })
    )
  })

  it('orgId 未指定時は --org-id を付けない（#1229）', async () => {
    emit(listed([{ name: 'client_a', path: '/reg/client_a' }]))
    await importProject('/repo', '/reg/client_a')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ args: ['project', 'import', '--json', '--ensure', '--', '/reg/client_a'] })
    )
  })

  it('常に --ensure を渡す（不足している標準フォルダを補完して取り込む・#1905）', async () => {
    emit(listed([{ name: 'client_x', path: '/reg/client_x' }]))
    await importProject('/repo', '/reg/client_x', 'acme', 'strategy')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        args: [
          'project',
          'import',
          '--json',
          '--ensure',
          '--org-id',
          'acme',
          '--project-type',
          'strategy',
          '--',
          '/reg/client_x',
        ],
      })
    )
  })

  it('--restructure / --only を一切渡さない（整理は opt-in・#1932 AC-2）', async () => {
    emit(listed([{ name: 'client_a', path: '/reg/client_a' }]))
    await importProject('/repo', '/reg/client_a', 'acme', 'strategy')
    const args = vi.mocked(doggies.spawnDoggies).mock.calls[0][0].args
    expect(args).not.toContain('--restructure')
    expect(args).not.toContain('--only')
  })

  it('projectType 指定時は --project-type を -- より前に渡す', async () => {
    emit(listed([{ name: 'client_a', path: '/reg/client_a' }]))
    await importProject('/repo', '/reg/client_a', undefined, 'software_dev')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        args: ['project', 'import', '--json', '--ensure', '--project-type', 'software_dev', '--', '/reg/client_a'],
      })
    )
  })
})

describe('removeProject', () => {
  it('project remove を叩き、残りの全件を resolve する', async () => {
    emit(listed([]))
    const result = await removeProject('/repo', '/reg/client_a')
    expect(result).toEqual([])
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ args: ['project', 'remove', '--json', '--', '/reg/client_a'] })
    )
  })
})

describe('createProject', () => {
  it('登録名は CLI 既定（basename）に委ね、--name を渡さない（#1740）', async () => {
    emit(listed([{ name: 'NewProj', path: '/ws/NewProj' }]))
    const result = await createProject('/repo', '/ws/NewProj')
    expect(result).toEqual([{ name: 'NewProj', path: '/ws/NewProj' }])
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ args: ['project', 'create', '--json', '--', '/ws/NewProj'] })
    )
  })

  it('orgId 指定時は --org-id を -- より前に渡す（#1229）', async () => {
    emit(listed([{ name: 'NewProj', path: '/ws/NewProj', org_id: 'acme' }]))
    await createProject('/repo', '/ws/NewProj', 'acme')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        args: ['project', 'create', '--json', '--org-id', 'acme', '--', '/ws/NewProj'],
      })
    )
  })

  it('projectType 指定時は --project-type を -- より前に渡す', async () => {
    emit(listed([{ name: 'DevProj', path: '/ws/DevProj' }]))
    await createProject('/repo', '/ws/DevProj', undefined, 'software_dev')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        args: ['project', 'create', '--json', '--project-type', 'software_dev', '--', '/ws/DevProj'],
      })
    )
  })
})

describe('relinkProject', () => {
  it('project relink を旧・新パスで叩き、保存後の全件を resolve する（#1315）', async () => {
    emit(listed([{ name: 'client_new', path: '/reg/client_new' }]))

    const result = await relinkProject('/repo', '/reg/client_old', '/reg/client_new')

    expect(result).toEqual([{ name: 'client_new', path: '/reg/client_new' }])
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        args: ['project', 'relink', '--json', '--', '/reg/client_old', '/reg/client_new'],
      })
    )
  })

  it('CLI の error イベント（マーカー無しの新パス等）は message を投げて reject する', async () => {
    emit({
      event: 'error',
      ts: '2026-01-01T00:00:00.000',
      level: 'error',
      stage: null,
      payload: { message: 'project ではありません: /nope' },
    })
    await expect(relinkProject('/repo', '/reg/client_old', '/nope')).rejects.toThrow(
      'project ではありません: /nope'
    )
  })

  it('missing フラグ付きの一覧をそのまま resolve する', async () => {
    emit(listed([{ name: 'gone', path: '/reg/gone', missing: true }]))
    const result = await listProjects('/repo')
    expect(result).toEqual([{ name: 'gone', path: '/reg/gone', missing: true }])
  })
})

// --- インポートの整理（--restructure・#1932）---------------------------------
//
// CLI は restructure_planned / restructure_applied を projects_listed の**前**に流す
// （#1906）。ここで検証するのは「途中イベントを拾いながら projects_listed で resolve する」
// という lib の契約であって、整理の中身（分類品質）は CLI 側の担当。

const planned = (
  items: RestructureItem[],
  unclassified: RestructureUnclassified[] = []
): DoggiesEnvelope => ({
  event: 'restructure_planned',
  ts: '2026-01-01T00:00:00.000',
  level: 'info',
  stage: null,
  payload: { items, unclassified, plan_path: '/reg/client_a/.doggies/restructure/plan.json' },
})

const ITEM: RestructureItem = {
  source: '20260801_定例.md',
  destination: '1_Communication',
  confidence: 0.9,
  reason: '定例会議の議事録',
}

describe('planRestructure', () => {
  it('restructure_planned を収集しつつ projects_listed で resolve する（AC-1）', async () => {
    emit([planned([ITEM], [{ ...ITEM, source: 'memo.bin', cause: 'low_confidence' }]), listed([])])

    const { projects, plan } = await planRestructure('/repo', '/reg/client_a')

    expect(projects).toEqual([])
    expect(plan?.items).toEqual([ITEM])
    expect(plan?.unclassified).toEqual([{ ...ITEM, source: 'memo.bin', cause: 'low_confidence' }])
    expect(plan?.plan_path).toBe('/reg/client_a/.doggies/restructure/plan.json')
  })

  it('--restructure を --ensure と併せて渡し、パスは -- の後ろに置く（AC-1）', async () => {
    emit([planned([]), listed([])])
    await planRestructure('/repo', '/reg/client_a', 'acme', 'strategy')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        secretCapabilities: ['codex'],
        args: [
          'project',
          'import',
          '--backend',
          'codex',
          '--json',
          '--ensure',
          '--restructure',
          '--org-id',
          'acme',
          '--project-type',
          'strategy',
          '--',
          '/reg/client_a',
        ],
      })
    )
  })

  it('restructure_planned が来なければ plan は null（projects は返る）', async () => {
    emit([listed([{ name: 'client_a', path: '/reg/client_a' }])])
    const { projects, plan } = await planRestructure('/repo', '/reg/client_a')
    expect(plan).toBeNull()
    expect(projects).toEqual([{ name: 'client_a', path: '/reg/client_a' }])
  })

  it('プラン生成の失敗（error イベント）は reject する', async () => {
    emit({
      event: 'error',
      ts: '2026-01-01T00:00:00.000',
      level: 'error',
      stage: null,
      payload: { message: '整理プランを生成できませんでした' },
    })
    await expect(planRestructure('/repo', '/reg/client_a')).rejects.toThrow('整理プランを生成できませんでした')
  })
})

describe('applyRestructure', () => {
  it('restructure_applied を収集しつつ projects_listed で resolve する（AC-1）', async () => {
    emit([
      {
        event: 'restructure_applied',
        ts: '2026-01-01T00:00:00.000',
        level: 'info',
        stage: null,
        payload: {
          moved: [{ ...ITEM, moved_to: '1_Communication/20260801_定例.md' }],
          skipped: [{ ...ITEM, source: '決算書.pdf', cause: 'collision' }],
          unclassified: [],
        },
      },
      listed([]),
    ])

    const { report } = await applyRestructure('/repo', '/reg/client_a', ['20260801_定例.md'])

    expect(report?.moved).toEqual([{ ...ITEM, moved_to: '1_Communication/20260801_定例.md' }])
    expect(report?.skipped).toEqual([{ ...ITEM, source: '決算書.pdf', cause: 'collision' }])
  })

  it('承認された source を --only で 1 件ずつ列挙する（AC-3）', async () => {
    emit([listed([])])
    await applyRestructure('/repo', '/reg/client_a', ['a.md', 'b.pdf'])
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({
        args: [
          'project',
          'import',
          '--json',
          '--ensure',
          '--restructure',
          '--only',
          'a.md',
          '--only',
          'b.pdf',
          '--',
          '/reg/client_a',
        ],
      })
    )
  })

  it('--project-type を再送しない（プラン相で設定済みの種別を二度書かない）', async () => {
    emit([listed([])])
    await applyRestructure('/repo', '/reg/client_a', ['a.md'])
    const args = vi.mocked(doggies.spawnDoggies).mock.calls[0][0].args
    expect(args).not.toContain('--project-type')
    expect(args).not.toContain('--org-id')
  })
})
