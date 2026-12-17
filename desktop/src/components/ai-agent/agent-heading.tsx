import type { ReactNode, Ref } from "react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { AgentAvatarImage } from "@/components/ai-agent/agent-avatar-image"
import { AGENT_DOG, AGENT_LABEL, type AgentKind } from "@/components/ai-agent/agents"
import { ModelBadge } from "@/components/ai-agent/model-badge"
import { cn } from "@/lib/utils"

/** 犬の見出し（Avatar・犬名・使用モデル）。表示条件と余白は画面が決める。 */
export function AgentHeading({ agent, className }: { agent: AgentKind; className?: string }) {
  useUiTranslation()
  return (
    <div className={cn("flex items-center gap-2", className)}>
      <Avatar className="bg-transparent">
        <AgentAvatarImage kind={agent} />
        <AvatarFallback className="bg-transparent">{AGENT_DOG[agent].slice(0, 1)}</AvatarFallback>
      </Avatar>
      <h2 className="fade-in slide-in-from-bottom-1 animate-in font-semibold text-lg duration-200">
        {uiT(AGENT_LABEL[agent])} {uiT(AGENT_DOG[agent])}
      </h2>
      <ModelBadge agent={agent} />
    </div>
  )
}

/** 「おすすめ操作」の見出し（#2271）と一覧の枠。中身（行）と表示条件は画面が決める。 */
export function SuggestionSection({ headingRef, className, children, showHeading = true }: { showHeading?: boolean; headingRef?: Ref<HTMLHeadingElement>; className?: string; children: ReactNode }) {
  useUiTranslation()
  return (
    <>
      {showHeading && <h3 ref={headingRef} tabIndex={-1} className="px-2 pb-2 text-sm font-medium">{uiT("おすすめ操作")}</h3>}
      <ul aria-label={uiT("おすすめ操作一覧")} className={className}>{children}</ul>
    </>
  )
}
