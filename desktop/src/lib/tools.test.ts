import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as doggies from './doggies'
import type { DoggiesEnvelope, SpawnDoggiesOptions } from './doggies'
import { allowTool, grantsForPlugin, invokePluginTool, listToolGrants, parseToolGrants, pluginToolArgs, revokeTool, toolSpec } from './tools'

const env = (event: string, payload: unknown = {}): DoggiesEnvelope =>
  ({ event, ts: '2026-01-01T00:00:00.000', level: 'info', stage: null, payload }) as unknown as DoggiesEnvelope

function mockSpawn(script: (o: SpawnDoggiesOptions) => void) {
  return vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (o) => {
    queueMicrotask(() => script(o))
    return { kill: async () => {}, terminate: async () => {} } as unknown as doggies.DoggiesHandle
  })
}

describe('tool grants（#2716）', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('parseToolGrants は grants をそのまま読み、崩れた項目は捨てる', () => {
    expect(parseToolGrants({ project_dir: '/p', grants: { 'fx:echo': [['a', 'b'], []], 'fx:bad': 'x' } })).toEqual({
      'fx:echo': [['a', 'b'], []],
    })
    expect(parseToolGrants(null)).toEqual({})
  })

  it('grantsForPlugin は plugin の許可を引数の先頭ごとにまとめ、spec を昇順にする', () => {
    const grants = { 'fx:b': [['r']], 'fx:a': [['r'], ['s', 't']], 'other:x': [['r']] }
    expect(grantsForPlugin(grants, 'fx')).toEqual([
      { prefix: ['r'], specs: ['fx:a', 'fx:b'] },
      { prefix: ['s', 't'], specs: ['fx:a'] },
    ])
    expect(grantsForPlugin(grants, 'nope')).toEqual([])
    expect(toolSpec('fx', 'a')).toBe('fx:a')
  })

  it('listToolGrants は project tool list --json を spawn し、tool_grants_listed を返す', async () => {
    const spy = mockSpawn((o) => o.onEvent?.(env('tool_grants_listed', { project_dir: '/p', grants: { 'fx:echo': [['r']] } })))
    await expect(listToolGrants('/r', '/p')).resolves.toEqual({ 'fx:echo': [['r']] })
    expect(spy.mock.calls[0][0]).toMatchObject({ repoRoot: '/r', args: ['project', 'tool', 'list', '/p', '--json'] })
  })

  it('allow は --yes を DIR より前に置き、tool_grant_refused は reason で reject', async () => {
    const spy = mockSpawn((o) => o.onEvent?.(env('tool_granted', { added: true })))
    await expect(allowTool('/r', '/p', 'fx:echo', ['github.com/o/r'])).resolves.toBeUndefined()
    expect(spy.mock.calls[0][0]).toMatchObject({ args: ['project', 'tool', 'allow', '--yes', '/p', 'fx:echo', 'github.com/o/r'] })
    expect(spy.mock.calls[0][0].cwd).toBeUndefined()
    mockSpawn((o) => o.onEvent?.(env('tool_grant_refused', { reason: 'host_only' })))
    await expect(allowTool('/r', '/p', 'fx:echo', ['x'])).rejects.toThrow('host_only')
  })

  it('revoke は許可 1 行を消し、無ければ not_granted で reject', async () => {
    const spy = mockSpawn((o) => o.onEvent?.(env('tool_grant_revoked')))
    await expect(revokeTool('/r', '/p', 'fx:echo', ['x'])).resolves.toBeUndefined()
    expect(spy.mock.calls[0][0]).toMatchObject({ args: ['project', 'tool', 'revoke', '/p', 'fx:echo', 'x'] })
    mockSpawn((o) => o.onEvent?.(env('tool_grant_refused', { reason: 'not_granted' })))
    await expect(revokeTool('/r', '/p', 'fx:echo', ['x'])).rejects.toThrow('not_granted')
  })

  it('invokePluginTool は道具名の直後に --yes を置き、cwd を project にして tool_result を返す', async () => {
    expect(pluginToolArgs('fx:echo', ['github.com/o/r'])).toEqual(['tool', 'fx:echo', '--yes', 'github.com/o/r'])
    const spy = mockSpawn((o) => o.onEvent?.(env('tool_result', { ok: true, message: 'done', outputs: { path: '~/x' } })))
    await expect(invokePluginTool('/r', '/p', 'fx:echo', ['github.com/o/r'])).resolves.toEqual({
      ok: true,
      message: 'done',
      outputs: { path: '~/x' },
    })
    expect(spy.mock.calls[0][0]).toMatchObject({ repoRoot: '/r', cwd: '/p', args: ['tool', 'fx:echo', '--yes', 'github.com/o/r'] })
    mockSpawn((o) => o.onEvent?.(env('tool_result', { ok: false, message: 'worktree_dirty: x', outputs: 'nope' })))
    await expect(invokePluginTool('/r', '/p', 'fx:echo', ['x'])).resolves.toEqual({ ok: false, message: 'worktree_dirty: x', outputs: {} })
    mockSpawn((o) => o.onEvent?.(env('tool_refused', { reason: 'approval_unavailable' })))
    await expect(invokePluginTool('/r', '/p', 'fx:echo', ['x'])).rejects.toThrow('approval_unavailable')
  })
})
