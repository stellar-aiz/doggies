import { useEffect, useMemo, useRef, useState, type ReactNode } from "react"

import { PluginSuggestionsContext, type PluginSuggestionsContextType } from "@/hooks/usePluginSuggestions"
import { appendAppLog } from "@/lib/app-log"
import { getPluginSuggestions, type PluginSuggestionGroup } from "@/lib/plugins"
import { REPO_ROOT } from "@/lib/repoRoot"

const log = (message: string) => {
  void appendAppLog(`[plugins] ${message}`).catch(() => {})
}

async function loadSuggestions(): Promise<PluginSuggestionGroup[]> {
  const suggestions = await getPluginSuggestions(REPO_ROOT)
  log(`listed husky suggestions=${suggestions.flatMap((g) => g.families.flatMap((f) => f.cards.map((c) => `${g.plugin}.${f.name}=${c.prompt}`))).join(",") || "-"}`)
  return suggestions
}

export function PluginSuggestionsProvider({ children }: { children: ReactNode }) {
  const [suggestions, setSuggestions] = useState<PluginSuggestionGroup[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const startedRef = useRef(false)

  useEffect(() => {
    // StrictMode の mount→cleanup→mount 二重実行で spawn が倍化しないようにする（他 provider と同じ規約）。
    if (startedRef.current) return
    startedRef.current = true
    loadSuggestions()
      .then(setSuggestions)
      .catch((error: unknown) => {
        log(`plugin suggestions failed detail=${error instanceof Error ? error.message : String(error)}`)
      })
      .finally(() => setIsLoading(false))
  }, [])

  const value = useMemo<PluginSuggestionsContextType>(() => ({ suggestions, isLoading }), [suggestions, isLoading])
  return <PluginSuggestionsContext.Provider value={value}>{children}</PluginSuggestionsContext.Provider>
}
