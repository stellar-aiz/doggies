import { createContext, useContext } from "react"
import type { PluginSuggestionGroup } from "@/lib/plugins"

export type PluginSuggestionsContextType = {
  suggestions: PluginSuggestionGroup[]
  isLoading: boolean
}

// 任意のおすすめ操作なので provider の外では内蔵の操作だけを表示する。
export const PluginSuggestionsContext = createContext<PluginSuggestionsContextType>({ suggestions: [], isLoading: false })

export function usePluginSuggestions() {
  return useContext(PluginSuggestionsContext)
}
