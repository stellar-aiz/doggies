// Read new chat records and their completed turns through the core CLI.
import type { DoggiesJournalChat, DoggiesJournalTurn } from './doggies'
import { spawnOneShot } from './doggies-oneshot'

// The wire types are the single declaration for saved conversations.
export type JournalChat = DoggiesJournalChat
export type JournalTurn = DoggiesJournalTurn

// 件数を持たない壊れた行を落とす（宣言された型に反する値が wire に載る場合の防御）。
function validChats(chats: DoggiesJournalChat[]): JournalChat[] {
  return chats.filter((s) => typeof s === 'object' && s !== null && typeof s.chat_key === 'string' && typeof s.turn_count === 'number')
}

/**
 * husky の全会話の一覧（開始の古い順）。本文は含めない（#173）。journal が無ければ空配列（#1325）。
 * 列挙の失敗は reject する（「履歴なし」と区別する）。
 */
export function loadHuskyChats(options: { repoRoot: string; projectDir: string }): Promise<JournalChat[]> {
  return spawnOneShot(options.repoRoot, ['husky', 'list-chats', '--json', '--', options.projectDir],
    'doggies husky list-chats closed without emitting a result',
    (envelope) => envelope.event === 'chats_listed' ? { value: validChats(envelope.payload.chats) } : undefined)
}

/** 1 会話の保存済みターン（古い順）。会話を選んだときだけ読む（#173）。 */
export function loadHuskyChatTurns(options: { repoRoot: string; projectDir: string; chatKey: string }): Promise<JournalTurn[]> {
  return spawnOneShot(options.repoRoot, ['husky', 'chat-turns', '--chat-key', options.chatKey, '--json', '--', options.projectDir],
    'doggies husky chat-turns closed without emitting a result',
    (envelope) => envelope.event === 'chat_turns_listed' && envelope.payload.chat_key === options.chatKey && Array.isArray(envelope.payload.turns)
      ? { value: envelope.payload.turns } : undefined)
}
