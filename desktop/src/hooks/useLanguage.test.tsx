// @vitest-environment jsdom
import { StrictMode } from "react"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useLanguage, useLanguageSync } from "./useLanguage"
import { applyLanguage, i18n, LANGUAGE_EVENT, LANGUAGE_STORAGE_KEY } from "@/lib/i18n"
const build = vi.hoisted(() => ({ development: false }))
vi.mock("@/lib/build-channel", () => ({
  settingsWindowTitle: (label: string) => build.development ? `${label} — doggies (DEV)` : label,
}))
const mocks = vi.hoisted(() => ({ emit: vi.fn(), listen: vi.fn(), stop: vi.fn(), log: vi.fn(), setTitle: vi.fn() }))
vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => true }))
vi.mock("@tauri-apps/api/event", () => ({ emit: mocks.emit, listen: mocks.listen }))
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => ({ setTitle: mocks.setTitle }) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: mocks.log }))
function Screen() {
  const syncError = useLanguageSync()
  const { language, setLanguage, error } = useLanguage()
  return <><p>{language}</p><input aria-label="draft" defaultValue="入力中の原文" />
    <button onClick={() => void setLanguage("en")}>English</button>
    <button onClick={() => void setLanguage("ja")}>日本語</button>
    {(error || syncError) && <p role="alert">{error || syncError}</p>}</>
}
beforeEach(() => {
  vi.clearAllMocks()
  build.development = false
  localStorage.removeItem(LANGUAGE_STORAGE_KEY)
  mocks.emit.mockResolvedValue(undefined)
  mocks.listen.mockResolvedValue(mocks.stop)
  mocks.log.mockResolvedValue(undefined)
  mocks.setTitle.mockResolvedValue(undefined)
  history.replaceState({}, "", "/")
  applyLanguage("ja")
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); applyLanguage("ja") })
describe("display language persistence and window lifecycle", () => {
  it.each([[null,"ja"],["ja","ja"],["en","en"],["fr","ja"]])("restores %s as %s", async (saved, expected) => {
    if (saved) localStorage.setItem(LANGUAGE_STORAGE_KEY, saved)
    render(<Screen />)
    await waitFor(() => expect(i18n.language).toBe(expected))
    expect(document.documentElement.lang).toBe(expected)
  })
  it("saves, broadcasts once, and preserves typed input", async () => {
    render(<Screen />)
    await waitFor(() => expect(mocks.listen).toHaveBeenCalled())
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "日本語の下書き.md" } })
    fireEvent.click(screen.getByText("English"))
    await waitFor(() => expect(mocks.emit).toHaveBeenCalledWith(LANGUAGE_EVENT, "en"))
    expect(mocks.emit).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("en")
    expect((screen.getByRole("textbox") as HTMLInputElement).value).toBe("日本語の下書き.md")
  })
  it("does not apply or broadcast when storage fails", async () => {
    render(<Screen />)
    await waitFor(() => expect(mocks.listen).toHaveBeenCalled())
    // 保存失敗は global ごと差し替えて作る（useTheme.test.tsx と同じ流儀）。`Storage.prototype` の spy は
    // Node 26（test-setup の plain object スタブは setItem が own property）で素通りし、
    // インスタンス側の spy は Node 24（jsdom の実 Storage は Proxy）で item 保存に化ける。
    const failing = {
      length: 0, clear: () => {}, getItem: () => null, key: () => null, removeItem: () => {},
      setItem: () => { throw new DOMException("sensitive input", "QuotaExceededError") },
    } as Storage
    vi.stubGlobal("localStorage", failing)
    fireEvent.click(screen.getByText("English"))
    expect(i18n.language).toBe("ja")
    expect(screen.getByRole("alert").textContent).toBe("言語を保存できませんでした")
    expect(mocks.emit).not.toHaveBeenCalled()
    expect(mocks.log.mock.calls.flat().join(" ")).not.toContain("sensitive input")
  })
  it("restores the saved language after send failure", async () => {
    mocks.emit.mockRejectedValue(new Error("offline"))
    const view = render(<Screen />)
    fireEvent.click(screen.getByText("English"))
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Language saved"))
    view.unmount()
    render(<Screen />)
    await waitFor(() => expect(screen.getByText("en")).toBeTruthy())
  })
  it("covers pending registration, rejects invalid events, does not echo, and cleans up StrictMode listeners", async () => {
    let finish!: (stop: () => void) => void
    let receive!: (event: { payload: unknown }) => void
    mocks.listen.mockImplementation((_name, callback) => {
      receive = callback
      return new Promise(resolve => { finish = resolve })
    })
    const view = render(<Screen />)
    localStorage.setItem(LANGUAGE_STORAGE_KEY, "en")
    await act(async () => { finish(mocks.stop) })
    expect(i18n.language).toBe("en")
    act(() => receive({ payload: "ja" }))
    expect(i18n.language).toBe("ja")
    act(() => receive({ payload: { unexpected: "private" } }))
    expect(i18n.language).toBe("ja")
    expect(mocks.emit).not.toHaveBeenCalled()
    view.unmount()
    expect(mocks.stop).toHaveBeenCalledTimes(1)
    mocks.listen.mockResolvedValue(mocks.stop)
    const strict = render(<StrictMode><Screen /></StrictMode>)
    await waitFor(() => expect(mocks.listen).toHaveBeenCalledTimes(3))
    strict.unmount()
    await waitFor(() => expect(mocks.stop).toHaveBeenCalledTimes(3))
  })
  it("preserves DEV in settings native titles across language changes", async () => {
    build.development = true
    history.replaceState({}, "", "/?window=settings")
    render(<Screen />)
    await waitFor(() => expect(mocks.setTitle).toHaveBeenCalledWith("設定 — doggies (DEV)"))
    fireEvent.click(screen.getByText("English"))
    await waitFor(() => expect(mocks.setTitle).toHaveBeenCalledWith("Settings — doggies (DEV)"))
    fireEvent.click(screen.getByText("日本語"))
    await waitFor(() => expect(mocks.setTitle).toHaveBeenLastCalledWith("設定 — doggies (DEV)"))
  })
  it("reports subscription failure and updates the native settings title", async () => {
    history.replaceState({}, "", "/?window=settings")
    mocks.listen.mockRejectedValue(new Error("unavailable"))
    render(<Screen />)
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("言語の同期を開始できませんでした"))
    fireEvent.click(screen.getByText("English"))
    await waitFor(() => expect(mocks.setTitle).toHaveBeenCalledWith("Settings"))
  })
})
