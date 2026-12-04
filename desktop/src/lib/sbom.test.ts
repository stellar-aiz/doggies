import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  defaultExportName,
  facetValues,
  filterRows,
  getSbom,
  licenseBreakdown,
  licenseLabel,
  notableComponents,
  summarizeSbom,
  toRows,
  __testing,
} from './sbom'
import type { DoggiesSbomDocument, DoggiesSbomRead } from './sbom'
import * as doggies from './doggies'
import type { DoggiesEnvelope } from './doggies'

function emit(payload: DoggiesSbomRead) {
  const envelope: DoggiesEnvelope = {
    event: 'sbom_read',
    ts: '2026-01-01T00:00:00.000',
    level: payload.status === 'ok' ? 'info' : 'warning',
    stage: null,
    payload,
  }
  vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
    options.onEvent(envelope)
    return {} as never
  })
}

const DOC: DoggiesSbomDocument = {
  specVersion: '1.6',
  metadata: {
    timestamp: '2026-09-16T00:00:00Z',
    component: {
      name: 'doggies-desktop',
      version: '0.12.0',
      properties: [
        { name: 'doggies:commit', value: 'f020f5c1' },
        { name: 'doggies:build-kind', value: 'slim' },
      ],
    },
    properties: [
      { name: 'doggies:unresolved', value: 'なし' },
      { name: 'doggies:license-coverage', value: 'pypi 93/93 / npm 615/615 / cargo 530/531' },
    ],
  },
  components: [
    {
      name: 'requests',
      version: '2.34.2',
      scope: 'required',
      licenses: [{ license: { id: 'Apache-2.0' } }],
      properties: [{ name: 'doggies:ecosystem', value: 'pypi' }],
    },
    {
      name: 'certifi',
      version: '2026.1.1',
      scope: 'required',
      licenses: [{ license: { id: 'MPL-2.0' } }],
      properties: [{ name: 'doggies:ecosystem', value: 'pypi' }],
    },
    {
      name: 'vite',
      version: '7.2.4',
      scope: 'excluded',
      licenses: [{ expression: 'MIT OR Apache-2.0 OR LGPL-2.1-or-later' }],
      properties: [{ name: 'doggies:ecosystem', value: 'npm' }],
    },
    {
      name: 'mystery',
      version: '1.0.0',
      scope: 'required',
      properties: [{ name: 'doggies:ecosystem', value: 'npm' }],
    },
    {
      name: 'react',
      version: '19.2.0',
      scope: 'required',
      licenses: [{ license: { id: 'MIT' } }],
      properties: [{ name: 'doggies:ecosystem', value: 'npm' }],
    },
  ],
}

describe('getSbom', () => {
  beforeEach(() => {
    __testing.resetSbomCache()
    vi.restoreAllMocks()
  })

  it('deps sbom --json の sbom_read を resolve する', async () => {
    emit({ status: 'ok', source: '/x/sbom.cdx.json', sbom: DOC })
    const result = await getSbom('/repo')
    expect(result.status).toBe('ok')
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ repoRoot: '/repo', args: ['deps', 'sbom', '--json'] })
    )
  })

  it('読めなかった結果も理由ごと resolve する（例外にしない）', async () => {
    emit({ status: 'missing', source: '/x/sbom.cdx.json', reason: '同梱されていません' })
    const result = await getSbom('/repo')
    expect(result).toMatchObject({ status: 'missing', reason: '同梱されていません' })
  })

  it('2 度目はサブプロセスを起動し直さない（メモ化）', async () => {
    emit({ status: 'ok', source: '/x/sbom.cdx.json', sbom: DOC })
    await getSbom('/repo')
    await getSbom('/repo')
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(1)
  })
})

describe('summarizeSbom', () => {
  it('metadata の自己申告を取り出す', () => {
    expect(summarizeSbom(DOC)).toEqual({
      name: 'doggies-desktop',
      version: '0.12.0',
      commit: 'f020f5c1',
      buildKind: 'slim',
      generatedAt: '2026-09-16T00:00:00Z',
      unresolved: 'なし',
      licenseCoverage: 'pypi 93/93 / npm 615/615 / cargo 530/531',
      componentCount: 5,
    })
  })

  it('申告が無い項目は null / 空配列にする（偽の値を作らない）', () => {
    const s = summarizeSbom({ components: [] })
    expect(s.buildKind).toBeNull()
    expect(s.unresolved).toBeNull()
    expect(s).not.toHaveProperty('declarationCheck')
  })
})

describe('licenseLabel', () => {
  it('id / expression の双方を読む', () => {
    expect(licenseLabel({ name: 'a', licenses: [{ license: { id: 'MIT' } }] })).toBe('MIT')
    expect(licenseLabel({ name: 'b', licenses: [{ expression: 'MIT OR Apache-2.0' }] })).toBe('MIT OR Apache-2.0')
  })

  it('license が無いものを MIT 等に紛れさせず「不明」にする', () => {
    expect(licenseLabel({ name: 'c' })).toBe('不明')
  })
})

describe('licenseBreakdown / notableComponents', () => {
  const rows = toRows(DOC)

  it('件数の多い順に並ぶ', () => {
    const counts = licenseBreakdown(rows).map((l) => l.count)
    expect(counts).toEqual([...counts].sort((a, b) => b - a))
  })

  it('LGPL / MPL に要告知の印がつく（expression 内でも拾う）', () => {
    const notable = licenseBreakdown(rows).filter((l) => l.notable).map((l) => l.license)
    expect(notable).toEqual(expect.arrayContaining(['MPL-2.0', 'MIT OR Apache-2.0 OR LGPL-2.1-or-later']))
    expect(notable).not.toContain('MIT')
  })

  it('LGPL / MPL の component を個別に名指しする', () => {
    expect(notableComponents(rows).map((c) => c.name)).toEqual(['vite', 'certifi'])
  })
})

describe('filterRows / facetValues', () => {
  const rows = toRows(DOC)

  it('選択肢は実データに在る値だけ', () => {
    expect(facetValues(rows, 'scope')).toEqual(['excluded', 'required'])
    expect(facetValues(rows, 'ecosystem')).toEqual(['npm', 'pypi'])
  })

  it('scope で絞り込める', () => {
    expect(filterRows(rows, { scope: 'excluded' }).map((r) => r.name)).toEqual(['vite'])
  })

  it('ecosystem で絞り込める', () => {
    expect(filterRows(rows, { ecosystem: 'pypi' }).map((r) => r.name)).toEqual(['requests', 'certifi'])
  })

  it('scope と ecosystem は AND で効く', () => {
    expect(filterRows(rows, { scope: 'required', ecosystem: 'npm' }).map((r) => r.name)).toEqual([
      'mystery',
      'react',
    ])
  })

  it('名前・ライセンスで検索できる', () => {
    expect(filterRows(rows, { query: 'req' }).map((r) => r.name)).toEqual(['requests'])
    expect(filterRows(rows, { query: 'mpl' }).map((r) => r.name)).toEqual(['certifi'])
  })
})

describe('defaultExportName', () => {
  it('version と build-kind で取り違えないファイル名にする', () => {
    expect(defaultExportName(summarizeSbom(DOC))).toBe('sbom-0.12.0-slim.cdx.json')
  })

  it('申告が欠けていても壊れた名前にしない', () => {
    expect(defaultExportName(summarizeSbom({}))).toBe('sbom.cdx.json')
  })
})
