// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest"
import { act, cleanup, renderHook } from "@testing-library/react"
import { useOnlineStatus } from "./use-online-status"

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function goOnline(online: boolean) {
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(online)
  act(() => { window.dispatchEvent(new Event(online ? "online" : "offline")) })
}

it("#3103 follows the OS offline and online events and stops listening after unmount", () => {
  const { result, unmount } = renderHook(() => useOnlineStatus())
  expect(result.current).toBe(true)
  goOnline(false)
  expect(result.current).toBe(false)
  goOnline(true)
  expect(result.current).toBe(true)

  const remove = vi.spyOn(window, "removeEventListener")
  unmount()
  expect(remove).toHaveBeenCalledWith("online", expect.any(Function))
  expect(remove).toHaveBeenCalledWith("offline", expect.any(Function))
})

it("#3103 starts offline when the app opens without a network", () => {
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false)
  const { result } = renderHook(() => useOnlineStatus())
  expect(result.current).toBe(false)
})
