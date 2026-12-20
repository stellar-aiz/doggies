// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ZOOM_INDICATOR_VISIBLE_MS, ZoomIndicator } from "@/components/zoom-indicator"

const native = vi.hoisted(() => ({ scale: 1, appLog: vi.fn(async () => {}) }))
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => ({ scaleFactor: async () => native.scale }) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: native.appLog }))

function setDevicePixelRatio(value: number) {
  Object.defineProperty(window, "devicePixelRatio", { configurable: true, value })
}

async function resizeTo(ratio: number, scale = native.scale) {
  native.scale = scale
  setDevicePixelRatio(ratio)
  await act(async () => { window.dispatchEvent(new Event("resize")) })
}

const readout = () => screen.queryByTestId("zoom-indicator")?.textContent ?? null

describe("ZoomIndicator (#373)", () => {
  beforeEach(() => { vi.useFakeTimers(); native.scale = 1; setDevicePixelRatio(1) })
  afterEach(() => { cleanup(); vi.useRealTimers() })

  it("shows nothing until the zoom changes", async () => {
    await act(async () => { render(<ZoomIndicator />) })
    expect(readout()).toBeNull()
  })

  it("shows the WebView zoom briefly after each change, excluding the OS scale", async () => {
    native.scale = 2
    setDevicePixelRatio(2)
    await act(async () => { render(<ZoomIndicator />) })
    await resizeTo(2.799999952316284) // WKWebView pageZoom 1.4 on a 2x display
    expect(readout()).toBe("140%")
    await act(async () => { vi.advanceTimersByTime(ZOOM_INDICATOR_VISIBLE_MS - 1) })
    await resizeTo(1.8)
    expect(readout()).toBe("90%")
    await act(async () => { vi.advanceTimersByTime(ZOOM_INDICATOR_VISIBLE_MS - 1) })
    expect(readout()).toBe("90%")
    await act(async () => { vi.advanceTimersByTime(1) })
    expect(readout()).toBeNull()
  })

  it("stays hidden when only the OS scale changes", async () => {
    await act(async () => { render(<ZoomIndicator />) })
    await resizeTo(1.5, 1.5) // moved to a 150% display at the same zoom
    expect(readout()).toBeNull()
  })
})
