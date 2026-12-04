import type { ComponentProps, ReactNode } from "react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Textarea } from "@/components/ui/textarea"
import { cn } from "@/lib/utils"

/**
 * スキル起動ランチャーの質問（#2783）。質問文に「（必須）」「（任意）」の印を付け、答える部分を children に置く。
 * 質問文（翻訳済み）と必須かどうかは画面が決める。印の文言と色は部品が持つ。
 */
export function LauncherQuestion({ label, mark, children }: {
  label: string
  mark?: "required" | "optional"
  children?: ReactNode
}) {
  useUiTranslation()
  return (
    <div className="space-y-2">
      <p className="text-sm text-foreground">
        {label}
        {mark && (
          <span className={mark === "required" ? "text-destructive" : "text-muted-foreground"}>
            {uiT(mark === "required" ? "（必須）" : "（任意）")}
          </span>
        )}
      </p>
      {children}
    </div>
  )
}

/** ランチャーの自由記述欄。高さは 3 行に固定し、画面ごとに変えさせない（#2783）。 */
export function LauncherTextarea({ className, ...props }: Omit<ComponentProps<typeof Textarea>, "rows">) {
  return <Textarea rows={3} className={cn("resize-none border-primary text-sm", className)} {...props} />
}
