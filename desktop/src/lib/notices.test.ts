import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defaultNoticesName, exportNotices, getNotices, __testing } from './notices'
import type { DoggiesNoticesRead } from './notices'
import * as doggies from './doggies'
import type { DoggiesEnvelope } from './doggies'
import * as dialog from './dialog'
import { invoke } from '@tauri-apps/api/core'

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }))

const BODY = '# Third-Party Notices\n\n| MIT | [licenses/MIT.txt](licenses/MIT.txt) | 400 |\n'

function emit(payload: DoggiesNoticesRead) {
  const envelope: DoggiesEnvelope = {
    event: 'notices_read',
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

const OK: DoggiesNoticesRead = {
  status: 'ok',
  source: '/x/THIRD_PARTY_NOTICES.md',
  notices: BODY,
  license_texts: ['Apache-2.0', 'MIT'],
  license_texts_dir: '/x/licenses',
}

describe('getNotices', () => {
  beforeEach(() => {
    __testing.resetNoticesCache()
    vi.restoreAllMocks()
  })

  it('deps notices --json の notices_read を resolve する', async () => {
    emit(OK)
    const result = await getNotices('/repo')
    expect(result).toMatchObject({ status: 'ok', notices: BODY })
    expect(doggies.spawnDoggies).toHaveBeenCalledWith(
      expect.objectContaining({ repoRoot: '/repo', args: ['deps', 'notices', '--json'] })
    )
  })

  it('本文を加工せずそのまま渡す（画面と配布物を食い違わせない）', async () => {
    emit(OK)
    const result = await getNotices('/repo')
    expect(result.status === 'ok' && result.notices).toBe(BODY)
  })

  it('読めなかった結果も理由ごと resolve する（例外にしない）', async () => {
    emit({ status: 'missing', source: '/x/THIRD_PARTY_NOTICES.md', reason: '同梱されていません' })
    const result = await getNotices('/repo')
    expect(result).toMatchObject({ status: 'missing', reason: '同梱されていません' })
  })

  it('2 度目はサブプロセスを起動し直さない（メモ化）', async () => {
    emit(OK)
    await getNotices('/repo')
    await getNotices('/repo')
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(1)
  })

  it('失敗はキャッシュせず、次の呼び出しで再試行できる', async () => {
    vi.spyOn(doggies, 'spawnDoggies').mockRejectedValueOnce(new Error('spawn failed'))
    await expect(getNotices('/repo')).rejects.toThrow('spawn failed')
    emit(OK)
    await expect(getNotices('/repo')).resolves.toMatchObject({ status: 'ok' })
  })
})

describe('defaultNoticesName', () => {
  it('version 入りの名前にする（複数保存しても取り違えない）', () => {
    expect(defaultNoticesName('0.12.2')).toBe('THIRD_PARTY_NOTICES-0.12.2.md')
  })

  it('version が無くても壊れた名前にしない', () => {
    expect(defaultNoticesName(null)).toBe('THIRD_PARTY_NOTICES.md')
  })
})

describe('exportNotices', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.mocked(invoke).mockReset()
  })

  it('保存先を選んだら Rust 側へ元ファイルのコピーを頼む', async () => {
    vi.spyOn(dialog, 'chooseSavePath').mockResolvedValue('/dest/NOTICES.md')
    const dest = await exportNotices('/x/THIRD_PARTY_NOTICES.md', 'THIRD_PARTY_NOTICES-0.12.2.md')
    expect(dest).toBe('/dest/NOTICES.md')
    expect(invoke).toHaveBeenCalledWith('export_notices', {
      srcPath: '/x/THIRD_PARTY_NOTICES.md',
      destPath: '/dest/NOTICES.md',
    })
  })

  it('キャンセルしたら何も書かない', async () => {
    vi.spyOn(dialog, 'chooseSavePath').mockResolvedValue(null)
    expect(await exportNotices('/x/THIRD_PARTY_NOTICES.md', 'n.md')).toBeNull()
    expect(invoke).not.toHaveBeenCalled()
  })
})
