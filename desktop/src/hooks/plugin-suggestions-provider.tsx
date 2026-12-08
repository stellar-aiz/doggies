import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"

import { PluginSuggestionsContext, type PluginSuggestionsContextType } from "@/hooks/usePluginSuggestions"
import { appendAppLog } from "@/lib/app-log"
import { getPluginSuggestions, onPluginsChanged, type PluginSuggestionGroup } from "@/lib/plugins"
import { REPO_ROOT } from "@/lib/repoRoot"

const log = (message: string) => {
  void appendAppLog(`[plugins] ${message}`).catch(() => {})
}

async function loadSuggestions(): Promise<PluginSuggestionGroup[]> {
  const suggestions = await getPluginSuggestions(REPO_ROOT)
  log(`listed husky suggestions=${suggestions.flatMap((g) => g.families.flatMap((f) => f.cards.map((c) => `${g.plugin}.${f.name}=${c.prompt}`))).join(",") || "-"}`)
  return suggestions
}

const detail = (error: unknown) => (error instanceof Error ? error.message : String(error))

export function PluginSuggestionsProvider({ children }: { children: ReactNode }) {
  const [suggestions, setSuggestions] = useState<PluginSuggestionGroup[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const startedRef = useRef(false)

  // 読んで配る。失敗したら空のまま原因をログに残す。unmount 後の結果は捨てる。
  const disposedRef = useRef(false)
  const load = useCallback(() => loadSuggestions()
    .then((next) => { if (!disposedRef.current) setSuggestions(next) })
    .catch((error: unknown) => log(`plugin suggestions failed detail=${detail(error)}`)), [])

  useEffect(() => {
    // StrictMode の mount→cleanup→mount 二重実行で spawn が倍化しないようにする（他 provider と同じ規約）。
    if (startedRef.current) return
    startedRef.current = true
    void load().finally(() => setIsLoading(false))
  }, [load])

  // plugin が入れ替わったら（#74。依存パックからの取り込み）読み直す。再起動しなくても、次に開く会話に出る。
  useEffect(() => {
    disposedRef.current = false
    let stop: (() => void) | undefined
    onPluginsChanged(() => {
      log("plugins changed, reloading husky suggestions")
      void load()
    })
      .then((unlisten) => { if (disposedRef.current) unlisten(); else stop = unlisten })
      .catch((error: unknown) => log(`plugins changed listener failed detail=${detail(error)}`))
    return () => {
      disposedRef.current = true
      stop?.()
    }
  }, [load])

  const value = useMemo<PluginSuggestionsContextType>(() => ({ suggestions, isLoading }), [suggestions, isLoading])
  return <PluginSuggestionsContext.Provider value={value}>{children}</PluginSuggestionsContext.Provider>
}
