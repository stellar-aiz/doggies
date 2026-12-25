// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SetupProvider } from "./setup-provider"
import { useSetupState } from "./useSetupState"
import { runShepherdSetup, type RunSetupOptions } from "@/lib/setup"

vi.mock("@/lib/setup", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/setup")>()
  return { ...actual, runShepherdSetup: vi.fn() }
})

const handle = { kill: async () => {}, terminate: async () => {} }

function StateProbe() {
  const { states } = useSetupState()
  return <pre data-testid="states">{JSON.stringify(states)}</pre>
}

function currentStates() {
  return JSON.parse(screen.getByTestId("states").textContent ?? "{}")
}

function shepherdOptions(): RunSetupOptions {
  return vi.mocked(runShepherdSetup).mock.calls[0][0]
}

const build = vi.hoisted(() => ({ isFatBuild: false }))
vi.mock("@/lib/build-channel", () => build)

describe("SetupProvider diagnostics", () => {
  it("旧版の同意だけでは取得しない", () => {
    localStorage.removeItem("doggies-setup-consent-v3")
    localStorage.setItem("doggies-setup-consent-v2", "true")
    render(<SetupProvider><StateProbe /></SetupProvider>)
    expect(runShepherdSetup).not.toHaveBeenCalled()
  })

  it("パック導入をネットワークへの同意に読み替えない", () => {
    localStorage.setItem("doggies-setup-consent-v3", "pack")
    render(<SetupProvider><StateProbe /></SetupProvider>)
    expect(runShepherdSetup).not.toHaveBeenCalled()
  })

  it("fat では現行版でダウンロード同意済みでも通常取得を走らせない", () => {
    build.isFatBuild = true
    render(<SetupProvider><StateProbe /></SetupProvider>)
    expect(runShepherdSetup).not.toHaveBeenCalled()
  })

  beforeEach(() => {
    build.isFatBuild = false
    vi.clearAllMocks()
    localStorage.clear()
    localStorage.setItem("doggies-setup-consent-v3", "true")
    vi.mocked(runShepherdSetup).mockResolvedValue(handle)
    vi.spyOn(console, "error").mockImplementation(() => {})
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it("spawn rejectをsource=spawnの診断として保持する", async () => {
    vi.mocked(runShepherdSetup).mockRejectedValue(new Error("binary not found"))
    render(<SetupProvider><StateProbe /></SetupProvider>)

    await waitFor(() => expect(currentStates().shepherd.phase).toBe("failed"))
    expect(currentStates().shepherd.diagnostics.error).toEqual({
      source: "spawn",
      name: "Error",
      message: "binary not found",
    })
  })

  it("onErrorをsource=processとして保持し、run間でstateを分離する", async () => {
    render(<SetupProvider><StateProbe /></SetupProvider>)
    await waitFor(() => expect(runShepherdSetup).toHaveBeenCalledTimes(1))

    act(() => shepherdOptions().onError?.("invalid utf-8 sequence"))

    expect(currentStates().shepherd.phase).toBe("failed")
    expect(currentStates().shepherd.diagnostics.error).toEqual({
      source: "process",
      message: "invalid utf-8 sequence",
    })
    expect(Object.keys(currentStates())).toEqual(["shepherd"])
  })

  it("onCloseはcode/signalだけを保存し、phaseを変更しない", async () => {
    render(<SetupProvider><StateProbe /></SetupProvider>)
    await waitFor(() => expect(runShepherdSetup).toHaveBeenCalledTimes(1))

    act(() => shepherdOptions().onClose?.({ code: 0, signal: null }))

    expect(currentStates().shepherd.phase).toBe("idle")
    expect(currentStates().shepherd.diagnostics.exit).toEqual({ code: 0, signal: null })
  })
})
