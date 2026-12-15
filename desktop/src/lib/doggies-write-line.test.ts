// spawnDoggies のハンドルの writeLine（#177 第 5 段）。標準入力を開いたまま、JSON の 1 行ずつ指示を送る。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { spawnDoggies } from './doggies'

vi.mock('./secrets', () => ({ resolveSecretEnv: vi.fn().mockResolvedValue({}) }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn().mockResolvedValue(undefined) }))

const written: string[] = []
let write = async (data: string) => { written.push(data) }
vi.mock('@tauri-apps/plugin-shell', () => {
  const fakeCommand = {
    stdout: { on: vi.fn() },
    stderr: { on: vi.fn() },
    on: vi.fn(),
    spawn: vi.fn().mockResolvedValue({ pid: 4242, write: vi.fn((data: string) => write(data)) }),
  }
  return { Command: { create: vi.fn().mockReturnValue(fakeCommand) } }
})

const spawn = () => spawnDoggies({
  repoRoot: '/repo', args: ['react', 'watch', '--json', '--', '/proj'], secretCapabilities: [], onEvent: vi.fn(),
  stdinLine: '{"command":"mode","instant":false}',
})

beforeEach(() => {
  written.length = 0
  write = async (data: string) => { written.push(data) }
})

describe('writeLine', () => {
  it('起動の 1 行の後に、1 行ずつ改行を付けて書く', async () => {
    const handle = await spawn()
    await handle.writeLine('{"command":"mode","instant":true}')
    await handle.writeLine('{"command":"stop"}')
    expect(written).toEqual(['{"command":"mode","instant":false}\n', '{"command":"mode","instant":true}\n', '{"command":"stop"}\n'])
  })

  it('前の 1 行を書き終えるまで次を書かない。前が失敗しても次は書く', async () => {
    const handle = await spawn()
    written.length = 0 // 起動の 1 行
    const started: string[] = []
    let finishFirst!: () => void
    write = (data: string) => {
      started.push(data)
      if (started.length === 1) return new Promise<void>((_resolve, reject) => { finishFirst = () => reject(new Error('pipe')) })
      written.push(data)
      return Promise.resolve()
    }
    const first = handle.writeLine('{"command":"mode","instant":true}')
    const second = handle.writeLine('{"command":"mode","instant":false}')
    await Promise.resolve()
    await Promise.resolve()
    expect(started).toEqual(['{"command":"mode","instant":true}\n'])
    finishFirst()
    await expect(first).rejects.toThrow('pipe')
    await second
    expect(written).toEqual(['{"command":"mode","instant":false}\n'])
  })

  it('改行を含む値は書かずに断る', async () => {
    const handle = await spawn()
    await expect(handle.writeLine('{"a":1}\n{"command":"stop"}')).rejects.toThrow('single JSON line')
    await expect(handle.writeLine('{"a":1}\r')).rejects.toThrow('single JSON line')
    expect(written).toHaveLength(1)
  })
})
