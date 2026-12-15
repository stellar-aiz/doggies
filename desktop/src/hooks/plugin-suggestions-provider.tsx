import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"

import { PluginSuggestionsContext, type PluginSuggestionsContextType } from "@/hooks/usePluginSuggestions"
import { appendAppLog, recordAppDiagnostic } from "@/lib/app-log"
import {
  listPlugins, onPluginsChanged, parsePluginActions, parsePluginSuggestions, type PluginAction, type PluginSuggestionGroup,
} from "@/lib/plugins"
import { REPO_ROOT } from "@/lib/repoRoot"

const log = (message: string) => {
  void appendAppLog(`[plugins] ${message}`).catch(() => {})
}

type Listed = { suggestions: PluginSuggestionGroup[]; actions: PluginAction[] }

// main ウィンドウの plugin 一覧を覚えるのはこの provider だけ（#74）。`plugin list --json` を 1 回読み、
// husky のおすすめ操作とプロジェクト設定の入口（#2716）の両方をそこから作る。
async function loadPlugins(): Promise<Listed> {
  const plugins = await listPlugins(REPO_ROOT)
  const suggestions = parsePluginSuggestions(plugins)
  log(`listed husky suggestions=${suggestions.flatMap((g) => g.families.flatMap((f) => f.cards.map((c) => `${g.plugin}.${f.name}=${c.prompt}`))).join(",") || "-"}`)
  return { suggestions, actions: parsePluginActions(plugins) }
}

const EMPTY: Listed = { suggestions: [], actions: [] }

const detail = (error: unknown) => (error instanceof Error ? error.message : String(error))

export function PluginSuggestionsProvider({ children }: { children: ReactNode }) {
  const [listed, setListed] = useState<Listed>(EMPTY)
  const [isLoading, setIsLoading] = useState(true)
  const startedRef = useRef(false)

  // 読んで配る。失敗したら前の一覧のまま原因をログに残す（入口が読めなかったことは plugin_action list_failed）。
  // unmount 後の結果は捨てる。
  // 採るのは最後に始めた読み出しの結果だけ（遅れて終わった古い読み出しで、新しい一覧を上書きしない）。
  const disposedRef = useRef(false)
  const latestRef = useRef(0)
  const load = useCallback(() => {
    const seq = ++latestRef.current
    return loadPlugins()
      .then((next) => { if (!disposedRef.current && seq === latestRef.current) setListed(next) })
      .catch((error: unknown) => {
        log(`plugin suggestions failed detail=${detail(error)}`)
        recordAppDiagnostic({ event: "plugin_action", action: "list_failed" })
      })
  }, [])

  useEffect(() => {
    // StrictMode の mount→cleanup→mount 二重実行で spawn が倍化しないようにする（他 provider と同じ規約）。
    if (startedRef.current) return
    startedRef.current = true
    void load().finally(() => setIsLoading(false))
  }, [load])

  // plugin が入れ替わったら（#74。依存パックからの取り込み）読み直す。再起動しなくても、次に開く会話に出る。
  // 登録を外すかは effect ごとの `disposed` で決める（StrictMode の 2 回目の mount が ref を戻しても、1 回目の listener を残さない）。
  useEffect(() => {
    disposedRef.current = false
    let disposed = false
    let stop: (() => void) | undefined
    onPluginsChanged(() => {
      log("plugins changed, reloading husky suggestions")
      void load()
    })
      .then((unlisten) => { if (disposed) unlisten(); else stop = unlisten })
      .catch((error: unknown) => log(`plugins changed listener failed detail=${detail(error)}`))
    return () => {
      disposedRef.current = true
      disposed = true
      stop?.()
    }
  }, [load])

  const value = useMemo<PluginSuggestionsContextType>(() => ({ ...listed, isLoading }), [listed, isLoading])
  return <PluginSuggestionsContext.Provider value={value}>{children}</PluginSuggestionsContext.Provider>
}
