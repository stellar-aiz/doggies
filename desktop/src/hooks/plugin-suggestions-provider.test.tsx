// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { PluginSuggestionsProvider } from "./plugin-suggestions-provider"
import { usePluginSuggestions } from "./usePluginSuggestions"

const state = vi.hoisted(() => ({ getPluginSuggestions: vi.fn(), appLog: vi.fn() }))
vi.mock("@/lib/plugins", () => ({ getPluginSuggestions: state.getPluginSuggestions }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: state.appLog }))

const logs = () => state.appLog.mock.calls.map(([line]) => String(line))

afterEach(cleanup)

beforeEach(() => {
  vi.resetAllMocks()
  state.appLog.mockResolvedValue(undefined)
  state.getPluginSuggestions.mockResolvedValue([])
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
})
