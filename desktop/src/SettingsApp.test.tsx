// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import type { ReactElement, ReactNode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import SettingsApp from "./SettingsApp"

const state = vi.hoisted(() => ({
  appLog: vi.fn(),
  backendPending: undefined as undefined | ((pending: boolean) => void),
  destroy: vi.fn(),
  listen: vi.fn(),
  mainApp: vi.fn(),
  networkDiagnostics: vi.fn(),
  page: vi.fn(),
  pending: undefined as undefined | ((pending: boolean) => void),
  projectsProvider: vi.fn(),
  rootRender: vi.fn(),
  secretsProvider: vi.fn(),
  stop: vi.fn(),
  bootstrap: false,
}))

vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({ destroy: state.destroy, onCloseRequested: state.listen, scaleFactor: async () => 1 }),
}))
vi.mock("@/lib/app-log", () => ({ installRendererDiagnostics: vi.fn(), installNetworkDiagnostics: state.networkDiagnostics,
  recordAppDiagnostic: vi.fn(), appendAppLog: state.appLog }))
vi.mock("@/hooks/projects-provider", () => ({
  ProjectsProvider: ({
    children,
    syncRole,
    onPendingChange,
  }: {
    children: ReactNode
    syncRole?: string
    onPendingChange?: (pending: boolean) => void
  }) => {
    state.projectsProvider({ syncRole, onPendingChange })
    state.pending = onPendingChange
    return children
  },
}))
vi.mock("@/hooks/secrets-provider", () => ({
  SecretsProvider: ({ children }: { children: ReactNode }) => {
    state.secretsProvider()
    return children
  },
}))
vi.mock("@/pages/SettingsPage", () => ({
  default: ({
    onDirtyChange,
    onPendingChange,
  }: {
    onDirtyChange?: (dirty: boolean) => void
    onPendingChange?: (pending: boolean) => void
  }) => {
    state.page()
    state.backendPending = onPendingChange
    return (
      <div>
        settings page
        <input
          aria-label="unsaved secret"
          onChange={(event) => onDirtyChange?.(event.target.value.length > 0)}
        />
      </div>
    )
  },
}))
vi.mock("./App.tsx", () => ({ default: state.mainApp }))
vi.mock("react-dom/client", async (original) => {
  const real = await original<typeof import("react-dom/client")>()
  return {
    ...real,
    createRoot: (...args: Parameters<typeof real.createRoot>) => state.bootstrap
      ? { render: state.rootRender }
      : real.createRoot(...args),
  }
})

let requested: (event: { preventDefault: () => void }) => void

beforeEach(() => {
  vi.clearAllMocks()
  state.bootstrap = false
  state.pending = undefined
  state.backendPending = undefined
  state.appLog.mockResolvedValue(undefined)
  state.destroy.mockResolvedValue(undefined)
  state.listen.mockImplementation(async (handler) => {
    requested = handler
    return state.stop
  })
})

afterEach(() => {
  cleanup()
  state.bootstrap = false
})

/** Native x / Cmd-W. Returns whether the app took the close over from the OS. */
async function nativeClose(): Promise<boolean> {
  const preventDefault = vi.fn()
  await act(async () => requested({ preventDefault }))
  return preventDefault.mock.calls.length > 0
}

/** Native close on a window that must ask before closing. */
async function interceptedClose() {
  expect(await nativeClose()).toBe(true)
}

/** The in-app 「閉じる」 button, which always goes through the app's own close path. */
function clickClose() {
  fireEvent.click(screen.getByRole("button", { name: "閉じる" }))
}

describe("settings renderer ownership", () => {
  it("mounts only the current settings provider/page boundary", () => {
    render(<SettingsApp />)
    expect(state.projectsProvider).toHaveBeenCalledTimes(1)
    expect(state.projectsProvider).toHaveBeenCalledWith(expect.objectContaining({ syncRole: "settings" }))
    expect(state.pending).toBeTypeOf("function")
    expect(state.secretsProvider).toHaveBeenCalledTimes(1)
    expect(state.page).toHaveBeenCalledTimes(1)
    expect(state.mainApp).not.toHaveBeenCalled()
  })

  it("destroys once while a close is in flight", async () => {
    let settle!: () => void
    state.destroy.mockReturnValue(new Promise<void>((resolve) => { settle = resolve }))
    render(<SettingsApp />)

    clickClose()
    clickClose()
    expect(state.destroy).toHaveBeenCalledTimes(1)

    await act(async () => settle())
  })

  // #2021: main is never disabled, but the escape hatch has to survive this webview too.
  it("leaves a clean native close to the OS even when destroy always fails", async () => {
    state.destroy.mockRejectedValue(new Error("destroy failed"))
    render(<SettingsApp />)

    expect(await nativeClose()).toBe(false)
    expect(state.destroy).not.toHaveBeenCalled()
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("alertdialog")).toBeNull()
  })

  it("reports destroy failure and permits retry", async () => {
    state.destroy.mockRejectedValueOnce(new Error("destroy failed"))
    render(<SettingsApp />)

    clickClose()
    expect((await screen.findByRole("alert")).textContent).toContain("閉じられません")
    await waitFor(() => expect(state.appLog).toHaveBeenCalledWith(expect.stringContaining("destroy failed")))

    clickClose()
    expect(state.destroy).toHaveBeenCalledTimes(2)
  })

  it("keeps dirty input when close is cancelled and destroys only after discard", async () => {
    render(<SettingsApp />)
    const input = screen.getByRole("textbox", { name: "unsaved secret" })
    fireEvent.change(input, { target: { value: "not-saved" } })

    await interceptedClose()
    expect(state.destroy).not.toHaveBeenCalled()
    expect(screen.getByText("保存せずに閉じますか？")).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: "設定に戻る" }))
    expect((input as HTMLInputElement).value).toBe("not-saved")

    await interceptedClose()
    fireEvent.click(screen.getByRole("button", { name: "保存せず閉じる" }))
    await waitFor(() => expect(state.destroy).toHaveBeenCalledTimes(1))
  })

  it("keeps destroy single-flight after dirty-close confirmation", async () => {
    let settle!: () => void
    state.destroy.mockReturnValue(new Promise<void>((resolve) => { settle = resolve }))
    render(<SettingsApp />)
    fireEvent.change(screen.getByRole("textbox", { name: "unsaved secret" }), {
      target: { value: "not-saved" },
    })

    await interceptedClose()
    fireEvent.click(screen.getByRole("button", { name: "保存せず閉じる" }))
    await interceptedClose()
    expect(state.destroy).toHaveBeenCalledTimes(1)

    await act(async () => settle())
  })

  it("retains dirty input and permits retry when confirmed destroy fails", async () => {
    state.destroy.mockRejectedValueOnce(new Error("destroy failed"))
    render(<SettingsApp />)
    const input = screen.getByRole("textbox", { name: "unsaved secret" })
    fireEvent.change(input, { target: { value: "not-saved" } })

    await interceptedClose()
    fireEvent.click(screen.getByRole("button", { name: "保存せず閉じる" }))
    expect((await screen.findByRole("alert")).textContent).toContain("閉じられません")
    expect((input as HTMLInputElement).value).toBe("not-saved")

    await interceptedClose()
    fireEvent.click(screen.getByRole("button", { name: "保存せず閉じる" }))
    await waitFor(() => expect(state.destroy).toHaveBeenCalledTimes(2))
  })

  it("blocks clean and dirty close while a project operation is pending", async () => {
    render(<SettingsApp />)
    const input = screen.getByRole("textbox", { name: "unsaved secret" })
    fireEvent.change(input, { target: { value: "not-saved" } })
    act(() => state.pending?.(true))

    await interceptedClose()
    expect(state.destroy).not.toHaveBeenCalled()
    expect(screen.queryByRole("alertdialog")).toBeNull()
    expect(screen.getByRole("alert").textContent).toContain("設定を保存中")
    expect((input as HTMLInputElement).value).toBe("not-saved")

    fireEvent.change(input, { target: { value: "" } })
    await interceptedClose()
    expect(state.destroy).not.toHaveBeenCalled()

    act(() => state.pending?.(false))
    expect(await nativeClose()).toBe(false)
    clickClose()
    expect(state.destroy).toHaveBeenCalledTimes(1)
  })

  it("rechecks pending when discard is approved after confirmation opened", async () => {
    render(<SettingsApp />)
    const input = screen.getByRole("textbox", { name: "unsaved secret" })
    fireEvent.change(input, { target: { value: "not-saved" } })

    await interceptedClose()
    expect(screen.getByRole("alertdialog")).toBeTruthy()
    act(() => state.pending?.(true))
    fireEvent.click(screen.getByRole("button", { name: "保存せず閉じる" }))

    expect(state.destroy).not.toHaveBeenCalled()
    expect(screen.queryByRole("alertdialog")).toBeNull()
    expect(screen.getByRole("alert").textContent).toContain("設定を保存中")
    expect((input as HTMLInputElement).value).toBe("not-saved")

    act(() => state.pending?.(false))
    await interceptedClose()
    fireEvent.click(screen.getByRole("button", { name: "保存せず閉じる" }))
    await waitFor(() => expect(state.destroy).toHaveBeenCalledTimes(1))
  })

  it("unsubscribes after delayed listener registration", async () => {
    let settle!: (stop: () => void) => void
    state.listen.mockReturnValue(new Promise((resolve) => { settle = resolve }))
    const view = render(<SettingsApp />)
    view.unmount()

    await act(async () => settle(state.stop))
    expect(state.stop).toHaveBeenCalledTimes(1)
  })

  it("project と backend の pending を別々に保持して両方の完了まで close を止める", async () => {
    render(<SettingsApp />)
    act(() => state.pending?.(true))
    act(() => state.backendPending?.(true))
    act(() => state.pending?.(false))

    await interceptedClose()
    expect(state.destroy).not.toHaveBeenCalled()
    expect(screen.getByRole("alert").textContent).toContain("設定を保存中")

    act(() => state.backendPending?.(false))
    clickClose()
    await waitFor(() => expect(state.destroy).toHaveBeenCalledTimes(1))
  })
})

describe("bootstrap renderer dispatch", () => {
  it.each(["?window=settings", ""])("entry %s renders exactly one root", async (query) => {
    state.bootstrap = true
    window.history.replaceState({}, "", "/" + query)
    vi.resetModules()
    await import("./main")
    const strict = state.rootRender.mock.calls[0][0] as ReactElement<{ children: ReactElement }>
    const child = strict.props.children

    if (query) {
      expect((child.type as { name: string }).name).toBe("SettingsApp")
      expect(child.type).not.toBe(state.mainApp)
    } else {
      expect(child.type).toBe(state.mainApp)
    }
    expect(state.rootRender).toHaveBeenCalledTimes(1)
    expect(state.mainApp).not.toHaveBeenCalled()
    // #3103: only the main window records OS online state, so transitions are not doubled.
    expect(state.networkDiagnostics).toHaveBeenCalledTimes(query ? 0 : 1)
  })
})
