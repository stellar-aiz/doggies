// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { emit, listen, type EventCallback } from "@tauri-apps/api/event"
import { useTheme } from "./useTheme"

const appLog = vi.hoisted(() => vi.fn())
vi.mock("@tauri-apps/api/event", () => ({ emit: vi.fn(), listen: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: appLog }))

let receive: EventCallback<unknown>
const stop = vi.fn()

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  document.documentElement.classList.remove("dark")
  appLog.mockResolvedValue(undefined)
  vi.mocked(emit).mockResolvedValue(undefined)
  vi.mocked(listen).mockImplementation(async (_event, handler) => {
    receive = handler
    return stop
  })
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

// `setItem` だけが必ず失敗する Storage。`useTheme` が読むのは setItem/getItem だけだが、
// 差し替え中に別 API を触っても黙って undefined にならないよう Storage の面は揃えておく。
const failingStorage: Storage = {
  length: 0,
  clear: () => {},
  getItem: () => null,
  key: () => null,
  removeItem: () => {},
  setItem: () => {
    throw new Error("denied")
  },
}

describe("light/dark persistence and synchronization", () => {
  it.each(["system", "invalid", ""])("invalid stored %s falls back to light", (stored) => {
    localStorage.setItem("theme", stored)
    const { result } = renderHook(useTheme)
    expect(result.current.theme).toBe("light")
  })

  it("restores dark and applies it to the renderer DOM", () => {
    localStorage.setItem("theme", "dark")
    const { result } = renderHook(useTheme)
    expect(result.current.theme).toBe("dark")
    expect(document.documentElement.classList.contains("dark")).toBe(true)
  })

  it("saves and applies locally before broadcasting", async () => {
    const { result } = renderHook(useTheme)
    await act(async () => {})
    vi.mocked(emit).mockImplementation(async () => {
      expect(localStorage.getItem("theme")).toBe("dark")
      expect(document.documentElement.classList.contains("dark")).toBe(true)
    })

    await act(() => result.current.setTheme("dark"))
    expect(result.current.theme).toBe("dark")
    expect(emit).toHaveBeenCalledExactlyOnceWith("theme-changed", "dark")
  })

  it("receives valid values without re-emitting and ignores invalid payloads", async () => {
    const { result } = renderHook(useTheme)
    await act(async () => {})

    act(() => receive({ event: "theme-changed", id: 1, payload: "system" }))
    expect(result.current.theme).toBe("light")
    act(() => receive({ event: "theme-changed", id: 2, payload: "dark" }))
    expect(result.current.theme).toBe("dark")
    expect(document.documentElement.classList.contains("dark")).toBe(true)
    expect(emit).not.toHaveBeenCalled()
  })

  it("storage failure leaves the current theme unchanged and logs", async () => {
    const { result } = renderHook(useTheme)
    await act(async () => {})
    // 保存失敗の作り方は global ごと差し替える（#2083）。spy はどちらを張っても片方の環境で
    // 効かない: `Storage.prototype` は Node 26（test-setup の plain object スタブ。`setItem` が
    // own property なので prototype が解決経路に乗らない）で素通りし、オブジェクト側は
    // CI の Node 24（jsdom の実 Storage は Proxy で、defineProperty が「setItem という名前の
    // item を保存する」に化ける）で飲まれる。global 差し替えはどちらの実体にも依存しない。
    vi.stubGlobal("localStorage", failingStorage)

    await act(() => result.current.setTheme("dark"))
    expect(result.current.theme).toBe("light")
    expect(emit).not.toHaveBeenCalled()
    expect(result.current.error).toContain("保存できません")
    expect(appLog).toHaveBeenCalledWith(expect.stringContaining("save failed"))
  })

  it("broadcast failure preserves the saved local theme and logs", async () => {
    vi.mocked(emit).mockRejectedValue(new Error("denied"))
    const { result } = renderHook(useTheme)

    await act(() => result.current.setTheme("dark"))
    expect(result.current.theme).toBe("dark")
    expect(localStorage.getItem("theme")).toBe("dark")
    expect(result.current.error).toContain("同期に失敗")
    expect(appLog).toHaveBeenCalledWith(expect.stringContaining("broadcast failed"))
  })

  it("listener failure is visible and logged", async () => {
    vi.mocked(listen).mockRejectedValue(new Error("denied"))
    const { result } = renderHook(useTheme)

    await waitFor(() => expect(result.current.error).toContain("同期を開始できません"))
    expect(appLog).toHaveBeenCalledWith(expect.stringContaining("listener registration failed"))
  })

  it("cleans up a listener that resolves after unmount", async () => {
    let resolve!: (stop: () => void) => void
    vi.mocked(listen).mockReturnValue(new Promise((done) => { resolve = done }))
    const { unmount } = renderHook(useTheme)
    unmount()

    resolve(stop)
    await waitFor(() => expect(stop).toHaveBeenCalledTimes(1))
  })
})
