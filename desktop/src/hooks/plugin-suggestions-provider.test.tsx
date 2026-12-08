// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { PluginSuggestionsProvider } from "./plugin-suggestions-provider"
import { usePluginSuggestions } from "./usePluginSuggestions"

const state = vi.hoisted(() => ({ getPluginSuggestions: vi.fn(), onPluginsChanged: vi.fn(), appLog: vi.fn() }))
vi.mock("@/lib/plugins", () => ({ getPluginSuggestions: state.getPluginSuggestions, onPluginsChanged: state.onPluginsChanged }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: state.appLog }))

const logs = () => state.appLog.mock.calls.map(([line]) => String(line))

afterEach(cleanup)

beforeEach(() => {
  vi.resetAllMocks()
  state.appLog.mockResolvedValue(undefined)
  state.getPluginSuggestions.mockResolvedValue([])
  state.onPluginsChanged.mockResolvedValue(() => {})
})

describe("PluginSuggestionsProvider", () => {
  it("plugin の husky おすすめ操作を配り、取得に失敗したら空のまま原因をログに残す", async () => {
    state.getPluginSuggestions.mockResolvedValue([
      { plugin: "dd", families: [{ name: "research", title: "企業調査", cards: [{ title: "DD を始める", hint: "", prompt: "/dd:start" }] }] },
    ])
    function SuggestionProbe() {
      return <div data-testid="s">{usePluginSuggestions().suggestions.flatMap((g) => g.families.flatMap((f) => f.cards.map((c) => c.prompt))).join(",") || "none"}</div>
    }
    const { unmount } = render(<PluginSuggestionsProvider><SuggestionProbe /></PluginSuggestionsProvider>)
    await waitFor(() => expect(screen.getByTestId("s").textContent).toBe("/dd:start"))
    expect(logs()).toContain("[plugins] listed husky suggestions=dd.research=/dd:start")
    unmount()

    state.getPluginSuggestions.mockRejectedValue(new Error("boom"))
    render(<PluginSuggestionsProvider><SuggestionProbe /></PluginSuggestionsProvider>)
    await waitFor(() => expect(logs()).toContain("[plugins] plugin suggestions failed detail=boom"))
    expect(screen.getByTestId("s").textContent).toBe("none")
  })

  it("#74 AC-2: plugin の入れ替えの合図を受けたら読み直し、新しい plugin のグループを配る。外したら登録をやめる", async () => {
    const group = (plugin: string) => ({ plugin, families: [{ name: "f", title: "F", cards: [{ title: "t", hint: "", prompt: `/${plugin}:t` }] }] })
    state.getPluginSuggestions.mockResolvedValueOnce([]).mockResolvedValue([group("dd")])
    let fire: () => void = () => {}
    const unlisten = vi.fn()
    state.onPluginsChanged.mockImplementation(async (onChanged: () => void) => {
      fire = onChanged
      return unlisten
    })
    function PluginProbe() {
      return <div data-testid="p">{usePluginSuggestions().suggestions.map((g) => g.plugin).join(",") || "none"}</div>
    }
    const { unmount } = render(<PluginSuggestionsProvider><PluginProbe /></PluginSuggestionsProvider>)
    await waitFor(() => expect(state.getPluginSuggestions).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(state.onPluginsChanged).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId("p").textContent).toBe("none")

    act(() => fire())
    await waitFor(() => expect(screen.getByTestId("p").textContent).toBe("dd"))
    expect(logs()).toContain("[plugins] plugins changed, reloading husky suggestions")
    expect(logs()).toContain("[plugins] listed husky suggestions=dd.f=/dd:t")
    unmount()
    expect(unlisten).toHaveBeenCalled()
  })
})
