// 過去の会話を最後の発言の年月でまとめる（#173、Issue #412）。当年は月ごと、前年以前は年の下に月ごと、
// 日付の読めない会話（壊れた記録など）は「日付不明」にまとめる。並びは新しい順で、
// 各まとまりの中は渡された順（新しい順）を保つ。画面の開閉は呼び出し側が持つ。

export type MonthGroup<T> = { key: string; year: number; month: number; items: T[] }
export type HistoryGroup<T> =
  | ({ kind: "month" } & MonthGroup<T>)
  | { kind: "year"; key: string; year: number; months: MonthGroup<T>[]; count: number }
  | { kind: "unknown"; key: "unknown"; items: T[] }

const MONTH = /^(\d{4})-(\d{2})/

/** `YYYY-MM` のキー。開いた状態の既定（当月）を決めるのに使う。 */
export const monthKey = (year: number, month: number) => `${year}-${String(month).padStart(2, "0")}`

export function groupByMonth<T>(items: T[], dateOf: (item: T) => string, now: Date): HistoryGroup<T>[] {
  const months = new Map<string, MonthGroup<T>>()
  const unknown: T[] = []
  for (const item of items) {
    const match = MONTH.exec(dateOf(item))
    const year = match ? Number(match[1]) : NaN
    const month = match ? Number(match[2]) : NaN
    if (!match || month < 1 || month > 12) {
      unknown.push(item)
      continue
    }
    const key = monthKey(year, month)
    const group = months.get(key) ?? { key, year, month, items: [] }
    group.items.push(item)
    months.set(key, group)
  }
  const sorted = [...months.values()].sort((a, b) => b.key.localeCompare(a.key))
  const groups: HistoryGroup<T>[] = []
  const thisYear = now.getFullYear()
  for (const group of sorted) {
    if (group.year >= thisYear) {
      groups.push({ kind: "month", ...group })
      continue
    }
    const last = groups.at(-1)
    if (last?.kind === "year" && last.year === group.year) {
      last.months.push(group)
      last.count += group.items.length
    } else {
      groups.push({ kind: "year", key: String(group.year), year: group.year, months: [group], count: group.items.length })
    }
  }
  if (unknown.length > 0) groups.push({ kind: "unknown", key: "unknown", items: unknown })
  return groups
}
