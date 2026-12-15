// spawnDoggies のハンドルの writeLine（#177 第 5 段）。標準入力を開いたまま、JSON の 1 行ずつ指示を送る。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { spawnDoggies } from './doggies'

vi.mock('./secrets', () => ({ resolveSecretEnv: vi.fn().mockResolvedValue({}) }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn().mockResolvedValue(undefined) }))

const written: string[] = []
vi.mock('@tauri-apps/plugin-shell', () => {
  const fakeCommand = {
    stdout: { on: vi.fn() },
    stderr: { on: vi.fn() },
    on: vi.fn(),
    spawn: vi.fn().mockResolvedValue({ pid: 4242, write: vi.fn(async (data: string) => { written.push(data) }) }),
  }
  return { Command: { create: vi.fn().mockReturnValue(fakeCommand) } }
})

const spawn = () => spawnDoggies({
  repoRoot: '/repo', args: ['react', 'watch', '--json', '--', '/proj'], secretCapabilities: [], onEvent: vi.fn(),
  stdinLine: '{"command":"mode","instant":false}',
})

beforeEach(() => { written.length = 0 })

describe('writeLine', () => {
  it('起動の 1 行の後に、1 行ずつ改行を付けて書く', async () => {
    const handle = await spawn()
    await handle.writeLine('{"command":"mode","instant":true}')
    await handle.writeLine('{"command":"stop"}')
    expect(written).toEqual(['{"command":"mode","instant":false}\n', '{"command":"mode","instant":true}\n', '{"command":"stop"}\n'])
  })

  it('改行を含む値は書かずに断る', async () => {
    const handle = await spawn()
    await expect(handle.writeLine('{"a":1}\n{"command":"stop"}')).rejects.toThrow('single JSON line')
    await expect(handle.writeLine('{"a":1}\r')).rejects.toThrow('single JSON line')
    expect(written).toHaveLength(1)
  })
})
