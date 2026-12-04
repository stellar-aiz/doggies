// #3166: 所属の一覧の起動ラッパー。
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('./doggies', () => ({ spawnDoggies: vi.fn() }))

import * as doggies from './doggies'
import { listOrgs } from './orgs'

type Options = Parameters<typeof doggies.spawnDoggies>[0]

afterEach(() => vi.clearAllMocks())

describe('orgs（#3166）', () => {
  it('所属の一覧は org list --json の orgs_listed を返す', async () => {
    const orgs = [{ org_id: '_default', name: null, is_default: true, project_count: 0 }]
    vi.mocked(doggies.spawnDoggies).mockImplementation(async (options: Options) => {
      options.onEvent({ event: 'orgs_listed', ts: '', level: 'info', stage: null, payload: { orgs } } as never)
      return { kill: async () => {}, terminate: async () => {} } as never
    })
    await expect(listOrgs('/repo')).resolves.toEqual(orgs)
    expect(vi.mocked(doggies.spawnDoggies).mock.calls.at(-1)![0].args).toEqual(['org', 'list', '--json'])
  })
})
