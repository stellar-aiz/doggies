import { createContext, useContext } from "react"
import type { PluginAction, PluginSuggestionGroup } from "@/lib/plugins"

export type PluginSuggestionsContextType = {
  suggestions: PluginSuggestionGroup[]
  /** プロジェクト設定に出す plugin の入口（#2716）。suggestions と同じ 1 つの一覧から作る（#74）。 */
  actions: PluginAction[]
  isLoading: boolean
}

// 任意のおすすめ操作・入口なので、provider の外では内蔵の操作だけを表示し、plugin の入口は出さない。
export const PluginSuggestionsContext = createContext<PluginSuggestionsContextType>({ suggestions: [], actions: [], isLoading: false })

export function usePluginSuggestions() {
  return useContext(PluginSuggestionsContext)
}
