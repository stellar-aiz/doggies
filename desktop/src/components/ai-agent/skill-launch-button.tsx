import type { ComponentProps } from "react"
import type { LucideIcon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

type SkillLaunchButtonProps = Omit<ComponentProps<typeof Button>, "children"> & {
  icon: LucideIcon
  title: string
  hint?: string
  density?: "row" | "compact"
  tone?: "default" | "primary"
  iconClassName?: string
  /** 説明を 2 行で切る（plugin の skill の説明は LLM 向けで長い。#3274）。全文は title 属性で読める。 */
  clampHint?: boolean
  /**
   * 見出しの右に出す件数（#3551）。count が正の整数のときだけ出す。label は読み上げ用の訳済みの文で、
   * ボタンの名前は「見出し label」になる。渡さなければ、見た目も名前も今のまま。
   */
  badge?: { count: number; label: string }
}

/**
 * 全犬共通の起動ボタン。犬のスキルや主要な作業を始める操作はこれで描く。
 *
 * - `tone="default"`（省略時）: 静かなフラット行。おすすめ操作など、並べて選ばせる補助の起動に使う
 * - `tone="primary"`: 塗りつぶしの主ボタン。その画面の主操作にだけ使う（例: シェパードの
 *   「この場の会議を聴く」、#2586）。同じ主操作への入口が複数あるときは、それぞれに使ってよい
 *   （例: 会議 URL を貼ったあとの「オンラインで参加」、#3159）
 *
 * 色は design token（`--primary` 等）だけで表し、グローや多色枠は使わない（#2273）。
 */
export function SkillLaunchButton({
  icon: Icon,
  title,
  hint,
  density = "row",
  tone = "default",
  iconClassName,
  clampHint = false,
  badge,
  className,
  ...props
}: SkillLaunchButtonProps) {
  const compact = density === "compact"
  const primary = tone === "primary"
  const shownBadge = badge && Number.isInteger(badge.count) && badge.count > 0 ? badge : undefined

  return (
    <Button
      variant={primary ? "default" : "ghost"}
      aria-label={shownBadge ? `${title} ${shownBadge.label}` : title}
      className={cn(
        "group h-auto w-full justify-start rounded-xl text-left whitespace-normal",
        !primary && "bg-transparent hover:bg-muted/70 dark:hover:bg-muted/40",
        compact ? "min-h-9 gap-2 px-3 py-2" : "min-h-14 gap-3 px-3 py-2.5",
        className,
      )}
      {...props}
    >
      <span
        aria-hidden="true"
        className={cn(
          "flex shrink-0 items-center justify-center transition-colors",
          primary ? "text-primary-foreground" : "text-muted-foreground group-hover:text-foreground",
          compact ? "size-5" : "size-8",
        )}
      >
        <Icon className={cn(compact ? "size-4" : "size-5", iconClassName)} />
      </span>
      <span className="flex min-w-0 flex-1 flex-col items-start gap-0.5">
        {shownBadge ? (
          <span className="flex items-center gap-1.5">
            <span className={cn("font-medium", primary ? "text-primary-foreground" : "text-foreground", compact ? "text-xs" : "text-sm")}>{title}</span>
            <Badge aria-hidden="true" className="h-4 min-w-4 px-1 text-[10px]">{shownBadge.count}</Badge>
          </span>
        ) : (
          <span className={cn("font-medium", primary ? "text-primary-foreground" : "text-foreground", compact ? "text-xs" : "text-sm")}>{title}</span>
        )}
        {hint && (
          <span
            title={clampHint ? hint : undefined}
            className={cn("text-[11px] leading-4 font-normal", clampHint && "line-clamp-2", primary ? "text-primary-foreground/80" : "text-muted-foreground")}
          >
            {hint}
          </span>
        )}
      </span>
    </Button>
  )
}
