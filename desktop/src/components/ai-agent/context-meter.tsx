import { translate as uiT } from "@/lib/i18n"
import { Progress } from "@/components/ui/progress"

/** 文脈の消費。`percentage` が null なら取得に失敗した回の後（不明）。 */
export type ContextUsage = { percentage: number | null }

/**
 * 会話の文脈が上限に対してどこまで使われたか（#136）。割合か不明だけを受け取り、犬も job も知らない。
 * 値がまだ無いとき（新しい会話・開き直した直後）は何も描かない。色は変えず、長さと数字だけで伝える。
 */
export function ContextMeter({ usage }: { usage?: ContextUsage | null }) {
  if (!usage) return null
  const percent = usage.percentage == null ? null : Math.round(Math.min(100, Math.max(0, usage.percentage)))
  const label = percent == null ? uiT("文脈 不明") : uiT("文脈 {{value0}}%", { value0: percent })
  return (
    <div className="flex shrink-0 items-center gap-2">
      <span className="whitespace-nowrap text-xs text-muted-foreground">{label}</span>
      <Progress value={percent ?? 0} aria-label={label} className="h-1.5 w-16" />
    </div>
  )
}
