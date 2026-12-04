// Read new chat records and their completed turns through the core CLI.
import { spawnDoggies, type DoggiesJournalChat } from './doggies'

// The wire type is the single declaration for saved conversations.
export type JournalChat = DoggiesJournalChat
export type JournalTurn = JournalChat['turns'][number]

// turns 配列を持たない壊れた chat を落とす（宣言された型に反する値が wire に載る場合の防御）。
function validChats(chats: DoggiesJournalChat[]): JournalChat[] {
  return chats.filter((s) => typeof s === 'object' && s !== null && Array.isArray(s.turns))
}

/**
 * husky の全会話（開始の古い順）。journal が無ければ空配列（#1325）。
 * 列挙の失敗は reject する（「履歴なし」と区別する）。
 */
export function loadHuskyChats(options: { repoRoot: string; projectDir: string }): Promise<JournalChat[]> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      args: ['husky', 'list-chats', '--json', '--', options.projectDir],
      onEvent: (envelope) => {
        if (envelope.event === 'chats_listed') resolve(validChats(envelope.payload.chats))
        else if (envelope.event === 'error') fail(new Error(envelope.payload.message))
      },
      onClose: () => reject(new Error('doggies husky list-chats closed without emitting a result')),
      onError: fail,
    }).catch(fail)
  })
}
