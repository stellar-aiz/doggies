import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { TabsTrigger } from "@/components/ui/tabs"
import { Badge } from "@/components/ui/badge"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { AgentAvatarImage } from "@/components/ai-agent/agent-avatar-image"
import { AGENT_DOG, AGENT_LABEL, type AgentKind } from "@/components/ai-agent/agents"

/** タブで知らせる件数と、その意味の文言。件数が 0 のときは数字も説明も出さない。 */
export type AgentTabNotice = { count: number; label: string }

/**
 * 犬 1 匹分のタブ（Avatar・役割名・犬名と、知らせる件数）。どの犬を並べるか・件数の数え方は画面が決める。
 * タブを外側、説明の起点を内側の順で包む。逆に包むと、説明の開閉状態の `data-state` がタブの
 * `data-state="active"` を上書きし、選んでも選択中の見た目にならない（Issue #124）。
 * 本体のパネルと整備の検証用ページ（uat/maintenance-init.jsx）が同じこの組み方を使う（Issue #148）。
 */
export function AgentTab({ kind, notice }: { kind: AgentKind; notice?: AgentTabNotice }) {
  useUiTranslation()
  const shown = notice && notice.count > 0 ? notice : null
  return (
    <Tooltip>
      <TabsTrigger value={kind} className="text-xs" asChild>
        <TooltipTrigger>
          <span className="relative flex flex-col gap-0 leading-tight">
            <Avatar className="absolute top-1/2 right-full mr-1.5 size-6 shrink-0 -translate-y-1/2 bg-transparent">
              <AgentAvatarImage kind={kind} />
              <AvatarFallback className="bg-transparent text-[10px]">{AGENT_DOG[kind].slice(0, 1)}</AvatarFallback>
            </Avatar>
            <span>{uiT(AGENT_LABEL[kind])}</span>
            <span className="text-[10px] text-muted-foreground">{uiT(AGENT_DOG[kind])}</span>
            {shown && (
              <Badge
                aria-label={shown.label}
                className="absolute top-1/2 left-full ml-1.5 h-4 min-w-4 -translate-y-1/2 px-1 text-[10px]"
              >
                {shown.count}
              </Badge>
            )}
          </span>
        </TooltipTrigger>
      </TabsTrigger>
      {shown && <TooltipContent side="bottom">{shown.label}</TooltipContent>}
    </Tooltip>
  )
}
