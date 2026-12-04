import type { ComponentType, ReactNode } from "react"
import { Check, Play } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Button } from "@/components/ui/button"
import { useLauncherAttachments } from "@/components/ai-agent/launcher-attachments"

/**
 * スキル起動ランチャーの枠（#2783）。見出し帯と説明文を持ち、送信操作がある場合は送信後に「送信済み」にする。
 * 文言（翻訳済み）・押せる条件・押せない理由を出す条件は画面が決める。質問と入力欄は children に置く。
 */
export function LauncherFrame({ icon: Icon, title, description, action, fired, disabled, reason, onSubmit, children }: {
  icon: ComponentType<{ className?: string }>
  title: string
  description?: ReactNode
  action?: string
  fired?: boolean
  disabled?: boolean
  reason?: string
  onSubmit?: () => void
  children: ReactNode
}) {
  useUiTranslation()
  const attachments = useLauncherAttachments()
  return (
    <div className="rounded-2xl border border-border">
      <div className="flex items-center gap-2 border-b border-border px-4 py-2.5 text-sm font-medium text-foreground">
        <Icon className="size-4 shrink-0 text-muted-foreground" />
        {title}
      </div>

      <div className="space-y-4 px-4 py-3">
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
        {children}
        {onSubmit && action && <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <Button onClick={onSubmit} disabled={fired || disabled || attachments?.unready} className="gap-1.5">
            {fired ? <Check className="size-4" /> : <Play className="size-4" />}
            {fired ? uiT("送信済み") : action}
          </Button>
          {reason && <p className="text-xs text-muted-foreground">{reason}</p>}
        </div>}
      </div>
    </div>
  )
}
