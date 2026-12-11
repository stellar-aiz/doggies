// @vitest-environment jsdom
// 利用の許諾の起動ラッパー。CLI に渡す引数の並びを固定する（`--` の後ろに option を置くと、CLI が引数の誤りで終わる）。
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('./doggies', () => ({ spawnDoggies: vi.fn() }))
vi.mock('./app-log', () => ({ appendAppLog: vi.fn(() => Promise.resolve()) }))
vi.mock('@tauri-apps/api/path', () => ({ resolveResource: vi.fn() }))

import * as doggies from './doggies'
import { runActivationImport, runActivationStatus } from './activation'

type Options = Parameters<typeof doggies.spawnDoggies>[0]

function reply(payload: unknown) {
  vi.mocked(doggies.spawnDoggies).mockImplementation(async (options: Options) => {
    options.onEvent({ event: 'activation_status', ts: '', level: 'info', stage: null, payload } as never)
    return { kill: async () => {}, terminate: async () => {} } as never
  })
}

const lastArgs = () => vi.mocked(doggies.spawnDoggies).mock.calls.at(-1)![0].args

afterEach(() => vi.clearAllMocks())

describe('activation', () => {
  it('確認は status --json で読む', async () => {
    const payload = { allowed: false, account: { os: 'windows', machine: 'PC', name: 'user' }, store: '', checked_at: '', files: [] }
    reply(payload)
    await expect(runActivationStatus('/repo')).resolves.toEqual(payload)
    expect(lastArgs()).toEqual(['activation', 'status', '--json'])
  })

  it('読み込みは、option を -- の前に置き、選んだファイルだけを -- の後ろに渡す', async () => {
    reply({ allowed: true, files: [], imported: { result: 'ok', stored: 'copied', file: 'x.json' } })
    await runActivationImport('/repo', 'C:\\Users\\user\\Downloads\\key.json')
    expect(lastArgs()).toEqual(['activation', 'import', '--json', '--', 'C:\\Users\\user\\Downloads\\key.json'])
  })

  it('CLI が結果を返さずに終わったら、その旨で失敗する', async () => {
    vi.mocked(doggies.spawnDoggies).mockImplementation(async (options: Options) => {
      options.onClose?.(2 as never)
      return { kill: async () => {}, terminate: async () => {} } as never
    })
    await expect(runActivationStatus('/repo')).rejects.toThrow('doggies activation closed without a result')
  })
})
