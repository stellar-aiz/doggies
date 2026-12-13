// 会話履歴の読み取り（@/lib/chat-journal）の差し替え（#173）。テストは従来どおり「本文つきの会話」を
// 1 つの mock で返し、ここで一覧（本文なし）と会話ごとの本文取得の 2 つの口へ分ける。
import type { JournalChat, JournalTurn } from "@/lib/chat-journal"

type HistoryRow = Partial<Omit<JournalChat, "turn_count" | "preview">> & { turns?: Partial<JournalTurn>[] } & Record<string, unknown>

export function huskyHistoryMock(history: (...args: never[]) => Promise<HistoryRow[]>) {
  let rows: HistoryRow[] = []
  const keyOf = (row: HistoryRow, index: number) => row.chat_key ?? `nk1-${index.toString(16).padStart(64, "0")}`
  return {
    loadHuskyChats: async (...args: never[]): Promise<JournalChat[]> => {
      rows = await history(...args)
      return rows.map(({ turns = [], ...row }, index) => ({
        title: null, started_at: "", ...row, chat_key: keyOf(row, index), turn_count: turns.length,
        preview: turns[0] ? (turns[0].display_prompt ?? turns[0].prompt ?? "") : null,
      }) as JournalChat)
    },
    loadHuskyChatTurns: async ({ chatKey }: { chatKey: string }): Promise<JournalTurn[]> =>
      (rows.find((row, index) => keyOf(row, index) === chatKey)?.turns ?? []) as JournalTurn[],
  }
}
