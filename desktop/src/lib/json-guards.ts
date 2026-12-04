// doggies の JSONL envelope（payload は unknown）を読むときの型ガード。lib の parse はこれを使い、読んだ値を信用しない。

export const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

/** 空でない文字列ならそれ、そうでなければ null。 */
export const str = (v: unknown): string | null => (typeof v === 'string' && v.length > 0 ? v : null)

/** 文字列の配列として読めるものだけを残す。 */
export const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [])
