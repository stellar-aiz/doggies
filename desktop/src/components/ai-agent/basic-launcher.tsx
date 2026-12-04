import { useState } from "react"
import { Sparkles } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { LauncherFrame } from "@/components/ai-agent/launcher-frame"
import { LauncherInputs } from "@/components/ai-agent/launcher-inputs"

/** Existing commands may contain instructions after the skill name. Keep them verbatim. */
// eslint-disable-next-line react-refresh/only-export-components
export function composeBasicPrompt(prompt: string, request: string): string {
  const body = request.trim()
  return body ? `${prompt.trimEnd()} ${body}` : prompt
}

export function BasicLauncher({ title, prompt, question, placeholder, localizeCopy = false, fired, onSubmit }: {
  title: string
  prompt: string
  question?: string
  placeholder?: string
  /** Built-in copy uses translation keys; Plugin copy is displayed verbatim. */
  localizeCopy?: boolean
  fired?: boolean
  onSubmit: (prompt: string) => void
}) {
  useUiTranslation()
  const [request, setRequest] = useState("")

  return (
    <LauncherFrame
      icon={Sparkles}
      title={localizeCopy ? uiT(title) : title}
      action={uiT("開始する")}
      fired={fired}
      onSubmit={() => onSubmit(composeBasicPrompt(prompt, request))}
    >
      <LauncherInputs request={request} onRequestChange={setRequest} question={question} placeholder={placeholder} localizeCopy={localizeCopy} />
    </LauncherFrame>
  )
}
