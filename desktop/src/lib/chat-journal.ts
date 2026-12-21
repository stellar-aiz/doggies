// 保存済みの会話の一覧・本文を、両犬で共通の CLI（`{dog} list-chats` / `{dog} chat-turns`、Issue #412）から読む。
import type { DoggiesSavedChat, DoggiesSavedTurn } from './doggies'
import { spawnOneShot } from './doggies-oneshot'

// The wire types are the single declaration for saved conversations.
export type SavedChat = DoggiesSavedChat
export type SavedTurn = DoggiesSavedTurn
export type ChatDog = 'husky' | 'doberman'

// 鍵を持たない壊れた行を落とす（宣言された型に反する値が wire に載る場合の防御）。
function validChats(chats: DoggiesSavedChat[]): SavedChat[] {
  return chats.filter((s) => typeof s === 'object' && s !== null && typeof s.chat_key === 'string')
}

/**
 * 発言のある会話の一覧（最後の発言の新しい順、読めない会話は最後）。本文は含めない。履歴が無ければ空配列。
 * 列挙の失敗は reject する（「履歴なし」と区別する）。
 */
export function loadChats(options: { repoRoot: string; projectDir: string; dog: ChatDog }): Promise<SavedChat[]> {
  return spawnOneShot(options.repoRoot, [options.dog, 'list-chats', '--json', '--', options.projectDir],
    `doggies ${options.dog} list-chats closed without emitting a result`,
    (envelope) => envelope.event === 'chats_listed' ? { value: validChats(envelope.payload.chats) } : undefined)
}

/**
 * 1 会話の保存済みターン（保存した順）。会話を選んだときだけ読む。complete は、履歴の末尾に書き込みの中断による
 * 断片が無く、この会話のターンを欠けなく読めたか（他の会話の破損では偽にならない）。
 */
export function loadChatTurns(options: { repoRoot: string; projectDir: string; dog: ChatDog; chatKey: string }): Promise<{ turns: SavedTurn[]; complete: boolean }> {
  return spawnOneShot(options.repoRoot, [options.dog, 'chat-turns', '--chat-key', options.chatKey, '--json', '--', options.projectDir],
    `doggies ${options.dog} chat-turns closed without emitting a result`,
    (envelope) => envelope.event === 'chat_turns_listed' && envelope.payload.chat_key === options.chatKey && Array.isArray(envelope.payload.turns)
      ? { value: { turns: envelope.payload.turns, complete: envelope.payload.complete === true } } : undefined)
}
