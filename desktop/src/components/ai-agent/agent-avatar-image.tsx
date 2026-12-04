import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { AGENT_AVATAR, AGENT_DOG, type AgentKind } from "@/components/ai-agent/agents"
import { AvatarImage } from "@/components/ui/avatar"

export function AgentAvatarImage({ kind }: { kind: AgentKind }) {
  useUiTranslation()
  const src = AGENT_AVATAR[kind]

  if (!src) return null
  return <AvatarImage src={src} alt={uiT(AGENT_DOG[kind])} />
}
