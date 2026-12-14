import { cn } from "@/lib/utils"

type DotProps = {
  className?: string
  title?: string
  /** aria-label。省略時は title を読み上げに使う。 */
  label?: string
}

// 「稼働中」を示す点滅ドット（#1395）。プロジェクト行（聞き取り中）と左ペインの
// Agent 一覧で同じ見た目を使うため、定義をここ 1 箇所に置く。
export function RunningDot({ className, title, label }: DotProps) {
  return (
    <span
      className={cn("size-2 shrink-0 animate-pulse rounded-full bg-red-500", className)}
      title={title}
      aria-label={label ?? title}
    />
  )
}
