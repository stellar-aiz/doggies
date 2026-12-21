// 会話履歴の読み取り（@/lib/chat-journal）の差し替え（#173）。テストは「本文つきの会話」を
// 1 つの mock で返し、ここで一覧（本文なし）と会話ごとの本文取得の 2 つの口へ分ける。
// 一覧の並び（最後の発言の新しい順）は CLI が決めるので、テストが渡した順のまま返す（Issue #412）。
import type { SavedChat, SavedTurn } from "@/lib/chat-journal"

type HistoryRow = Partial<SavedChat> & { turns?: Partial<SavedTurn>[] } & Record<string, unknown>

export function huskyHistoryMock(history: (...args: never[]) => Promise<HistoryRow[]>) {
  let rows: HistoryRow[] = []
  const keyOf = (row: HistoryRow, index: number) => row.chat_key ?? `nk1-${index.toString(16).padStart(64, "0")}`
  return {
    loadChats: async (...args: never[]): Promise<SavedChat[]> => {
      rows = await history(...args)
      return rows.map(({ turns = [], ...row }, index) => ({
        title: null, backend: null, error: null,
        updated_at: turns.at(-1)?.at ?? null, last_run_id: turns.at(-1)?.run_id ?? null,
        ...row, chat_key: keyOf(row, index),
      }) as SavedChat)
    },
    loadChatTurns: async ({ chatKey }: { chatKey: string }): Promise<{ turns: SavedTurn[]; complete: boolean }> =>
      ({ turns: (rows.find((row, index) => keyOf(row, index) === chatKey)?.turns ?? []) as SavedTurn[], complete: true }),
  }
}
