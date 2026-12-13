// Read new chat records and their completed turns through the core CLI.
import { spawnDoggies, type DoggiesJournalChat, type DoggiesJournalTurn } from './doggies'

// The wire types are the single declaration for saved conversations.
export type JournalChat = DoggiesJournalChat
export type JournalTurn = DoggiesJournalTurn

// 件数を持たない壊れた行を落とす（宣言された型に反する値が wire に載る場合の防御）。
function validChats(chats: DoggiesJournalChat[]): JournalChat[] {
  return chats.filter((s) => typeof s === 'object' && s !== null && typeof s.chat_key === 'string' && typeof s.turn_count === 'number')
}

// 1 回だけ結果の envelope を受け取る CLI 呼び出し。失敗は reject する（「空」と区別する）。
function runOnce<T>(repoRoot: string, args: string[], pick: (envelope: Parameters<Parameters<typeof spawnDoggies>[0]['onEvent']>[0]) => T | undefined): Promise<T> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot,
      args,
      onEvent: (envelope) => {
        if (envelope.event === 'error') return fail(new Error(envelope.payload.message))
        const value = pick(envelope)
        if (value !== undefined) resolve(value)
      },
      onClose: () => reject(new Error(`doggies ${args.slice(0, 2).join(' ')} closed without emitting a result`)),
      onError: fail,
    }).catch(fail)
  })
}

/**
 * husky の全会話の一覧（開始の古い順）。本文は含めない（#173）。journal が無ければ空配列（#1325）。
 * 列挙の失敗は reject する（「履歴なし」と区別する）。
 */
export function loadHuskyChats(options: { repoRoot: string; projectDir: string }): Promise<JournalChat[]> {
  return runOnce(options.repoRoot, ['husky', 'list-chats', '--json', '--', options.projectDir],
    (envelope) => envelope.event === 'chats_listed' ? validChats(envelope.payload.chats) : undefined)
}

/** 1 会話の保存済みターン（古い順）。会話を選んだときだけ読む（#173）。 */
export function loadHuskyChatTurns(options: { repoRoot: string; projectDir: string; chatKey: string }): Promise<JournalTurn[]> {
  return runOnce(options.repoRoot, ['husky', 'chat-turns', '--chat-key', options.chatKey, '--json', '--', options.projectDir],
    (envelope) => envelope.event === 'chat_turns_listed' && envelope.payload.chat_key === options.chatKey && Array.isArray(envelope.payload.turns)
      ? envelope.payload.turns : undefined)
}
