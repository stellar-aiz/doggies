// spawnDoggies が doggies CLI の stderr を捨てず、アプリログへ残すことを検証する（#1763）。
//
// Windows の UAT 端末で husky チャットが総称エラーになったとき、原因（confinement setup
// 未実施）は stderr にだけ出ていたが desktop がそれを握り潰していたため、ユーザーにも
// 開発者にも何も届かなかった。confined 再実行より前に落ちるとプロジェクト内 RunLog は
// 1 行も書かれないので、「アプリログを開く」ボタンが指す先がここになる。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { invoke } from '@tauri-apps/api/core'
import { Command } from '@tauri-apps/plugin-shell'
import { spawnDoggies } from './doggies'

vi.mock('./secrets', () => ({ resolveSecretEnv: vi.fn().mockResolvedValue({}) }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn().mockResolvedValue(undefined) }))

// stderr / close のハンドラを掴んで、プロセス出力を手で流し込むための操作口。
let stderrHandler: ((chunk: string) => void) | null = null
let closeHandler: (() => void) | null = null

vi.mock('@tauri-apps/plugin-shell', () => {
  const fakeCommand = {
    stdout: { on: vi.fn() },
    stderr: {
      on: vi.fn((_event: string, cb: (chunk: string) => void) => {
        stderrHandler = cb
      }),
    },
    on: vi.fn((event: string, cb: () => void) => {
      if (event === 'close') closeHandler = cb
    }),
    spawn: vi.fn().mockResolvedValue({ pid: 4242 }),
  }
  return { Command: { create: vi.fn().mockReturnValue(fakeCommand) } }
})

const CHAT_ARGS = ['husky', 'chat', '--json', '--prompt', '分析して', '--', '/proj']

/** app_log_write に渡された message だけを取り出す。 */
function loggedMessages(): string[] {
  return vi
    .mocked(invoke)
    .mock.calls.filter(([command]) => command === 'app_log_write')
    .map(([, args]) => (args as { message: string }).message)
}

async function spawnChat(): Promise<void> {
  await spawnDoggies({ repoRoot: '/repo', args: CHAT_ARGS, secretCapabilities: [], onEvent: vi.fn() })
}

beforeEach(() => {
  stderrHandler = null
  closeHandler = null
  vi.mocked(invoke).mockClear()
  vi.mocked(invoke).mockResolvedValue(undefined)
})

describe('spawnDoggies の stderr → アプリログ', () => {
  it('stderr の各行をアプリログへ書く', async () => {
    await spawnChat()

    stderrHandler?.('Error: 専用ユーザーが見つかりません。\n')

    expect(loggedMessages()).toEqual(['[husky chat] Error: 専用ユーザーが見つかりません。'])
  })

  // 1 行 = 1 IPC にすると Rich の進捗出力で往復が行数ぶん膨らむ。行の帰属（prefix）は
  // 保ったまま chunk 単位で 1 回にまとめる、という契約をここで固定する。
  it('1 chunk に複数行が来たら、行ごとに prefix を付けて 1 回で書く', async () => {
    await spawnChat()

    stderrHandler?.('一行目\n二行目\n')

    expect(loggedMessages()).toEqual(['[husky chat] 一行目\n[husky chat] 二行目'])
  })

  it('行が chunk 境界で割れても結合してから記録する（未完の行では書かない）', async () => {
    await spawnChat()

    stderrHandler?.('専用ユーザーが')
    expect(loggedMessages()).toEqual([])

    stderrHandler?.('見つかりません\n')

    expect(loggedMessages()).toEqual(['[husky chat] 専用ユーザーが見つかりません'])
  })

  it('改行で終わらない最終行も close 時に取りこぼさない', async () => {
    await spawnChat()

    stderrHandler?.('最後の一行（改行なし）')
    expect(loggedMessages()).toEqual([])

    closeHandler?.()

    expect(loggedMessages()).toEqual(['[husky chat] 最後の一行（改行なし）'])
  })

  it('ログの prefix は verb までで、prompt やプロジェクトパスは載せない', async () => {
    await spawnChat()

    stderrHandler?.('なにか\n')

    const [message] = loggedMessages()
    expect(message.startsWith('[husky chat] ')).toBe(true)
    expect(message).not.toContain('分析して')
    expect(message).not.toContain('/proj')
  })

  it('呼び手が求めれば、applog に残すのと同じ行を prefix なしで渡す（#1656 AC-2）', async () => {
    const lines: string[] = []
    await spawnDoggies({ repoRoot: '/repo', args: ['list-tree', '--json', '--', '/proj'], secretCapabilities: [], onEvent: vi.fn(), onStderrLine: (line) => lines.push(line) })

    stderrHandler?.('一行目\n二行')
    closeHandler?.()

    expect(lines).toEqual(['一行目', '二行'])
    expect(loggedMessages()).toEqual(['[list-tree] 一行目', '[list-tree] 二行'])
  })

  it('アプリログの書き込みに失敗してもランを落とさない', async () => {
    vi.mocked(invoke).mockRejectedValue(new Error('log unavailable'))
    await spawnChat()

    expect(() => stderrHandler?.('なにか\n')).not.toThrow()
  })

  it('一括削除の起動失敗を件数・引数長・OS エラー番号で診断できる', async () => {
    const args = ['doberman', 'groom', '--json', '--only-stdin', '--', '/proj']
    const stdinLine = '["r4:husky:fixture-only"]'
    const create = vi.mocked(Command.create)
    const command = create.getMockImplementation()?.('exec-doggies', args)
    if (!command) throw new Error('missing mock command')
    vi.mocked(command.spawn).mockRejectedValueOnce('The filename or extension is too long. (os error 206)')

    await expect(spawnDoggies({
      repoRoot: '/repo', args, secretCapabilities: [], stdinLine, stdinItemCount: 1, onEvent: vi.fn(),
    })).rejects.toContain('os error 206')

    const [message] = loggedMessages()
    expect(JSON.parse(message.slice('desktop_lifecycle '.length))).toMatchObject({
      event: 'child_error', operation: 'doberman_groom', selected_count: 1,
      argv_chars: ['run', '--project', '/repo', 'doggies', ...args].join(' ').length,
      failure_stage: 'spawn', os_error: 206,
    })
    expect(message).not.toContain('fixture-only')
    expect(message).not.toContain('/proj')
  })
})
