import { describe, expect, it } from "vitest"
import { groupByStartMonth, monthKey } from "@/components/ai-agent/chat-history-groups"

const now = new Date(2026, 11, 13)
const group = (rows: [string, string][]) => groupByStartMonth(rows, ([, at]) => at, now)

describe("groupByStartMonth（#173）", () => {
  it("当年は月ごと、前年以前は年の下に月ごと、日付の無い会話は日付不明にまとめ、新しい順に並べる", () => {
    const groups = group([
      ["dec-2", "2026-12-10T09:00:00"],
      ["dec-1", "2026-12-01T09:00:00"],
      ["oct", "2026-10-31T23:59:59"],
      ["2025-nov", "2025-11-30T09:00:00"],
      ["2025-feb", "2025-02-01T09:00:00"],
      ["2024", "2024-06-01T09:00:00"],
      ["broken", ""],
    ])
    expect(groups.map((g) => [g.kind, g.key])).toEqual([
      ["month", "2026-12"], ["month", "2026-10"], ["year", "2025"], ["year", "2024"], ["unknown", "unknown"],
    ])
    expect(groups[0].kind === "month" && groups[0].items.map(([id]) => id)).toEqual(["dec-2", "dec-1"])
    const y2025 = groups[2]
    expect(y2025.kind === "year" && [y2025.count, y2025.months.map((m) => m.key)]).toEqual([2, ["2025-11", "2025-02"]])
  })

  it("月をまたいで続いた会話も開始月に 1 度だけ入る", () => {
    const groups = group([["crossing", "2026-11-30T23:50:00"]])
    expect(groups).toHaveLength(1)
    expect(groups[0].key).toBe(monthKey(2026, 11))
  })
})
