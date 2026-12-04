// @vitest-environment jsdom
// #3621: 名簿の取り込みの起動ラッパー。一覧は --dry-run、置き換えは --yes、選んだ人は --only で渡す。
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('./doggies', () => ({ spawnDoggies: vi.fn() }))
const appLog = vi.hoisted(() => ({ append: vi.fn(() => Promise.resolve()) }))
vi.mock('./app-log', () => ({ appendAppLog: appLog.append }))

import * as doggies from './doggies'
import { recordRosterImportFailure, rememberRosterDir, rememberedRosterDir, runRosterImport } from './roster'

type Options = Parameters<typeof doggies.spawnDoggies>[0]

function reply(payload: unknown) {
  vi.mocked(doggies.spawnDoggies).mockImplementation(async (options: Options) => {
    options.onEvent({ event: 'roster_imported', ts: '', level: 'info', stage: null, payload } as never)
    return { kill: async () => {}, terminate: async () => {} } as never
  })
}

const lastArgs = () => vi.mocked(doggies.spawnDoggies).mock.calls.at(-1)![0].args

afterEach(() => vi.clearAllMocks())

describe('roster（#3621）', () => {
  it('一覧は --dry-run で読み、名簿のフォルダは -- の後ろに渡す', async () => {
    const payload = { project: '/p', roster_dir: '/portal/people', team_file: '0_KeyContext/team.md', state: 'absent', result: 'dry_run', bundles: [], missing: [] }
    reply(payload)
    await expect(runRosterImport('/repo', '/p', '/portal/people', { dryRun: true })).resolves.toEqual(payload)
    expect(lastArgs()).toEqual(['roster', 'import', '--json', '--dir', '/p', '--dry-run', '--', '/portal/people'])
  })

  it('選んだ人は --only を繰り返して渡し、置き換えは --yes を付ける', async () => {
    reply({ result: 'replaced' })
    await runRosterImport('/repo', '/p', '/portal/people', { only: ['members:青木 一', 'partners/subcontracts'], yes: true })
    expect(lastArgs()).toEqual(['roster', 'import', '--json', '--dir', '/p', '--yes',
      '--only', 'members:青木 一', '--only', 'partners/subcontracts', '--', '/portal/people'])
  })

  it('CLI が拒んだ結果（failed）も、理由つきの結果として返す', async () => {
    reply({ result: 'failed', reason: 'roster_not_found' })
    await expect(runRosterImport('/repo', '/p', '/nowhere', { dryRun: true })).resolves.toMatchObject({ result: 'failed', reason: 'roster_not_found' })
  })

  it('前回のフォルダを覚え、失敗の記録に人の名前を載せない', () => {
    rememberRosterDir('/portal/people')
    expect(rememberedRosterDir()).toBe('/portal/people')
    recordRosterImportFailure('/p', '/portal/people', 'closed')
    expect(appLog.append).toHaveBeenCalledWith('[roster] import failed: project=/p roster_dir=/portal/people reason=closed')
  })
})
