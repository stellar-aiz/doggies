// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ZoomIndicator } from "@/components/zoom-indicator"

const native = vi.hoisted(() => ({ scale: 1, appLog: vi.fn(async () => {}) }))
vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => ({ scaleFactor: async () => native.scale }) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: native.appLog }))

function setDevicePixelRatio(value: number) {
  Object.defineProperty(window, "devicePixelRatio", { configurable: true, value })
}

describe("ZoomIndicator (#373)", () => {
  beforeEach(() => { native.scale = 1; setDevicePixelRatio(1) })
  afterEach(cleanup)

  it("shows 100% at the standard zoom even when the OS scale is not 100%", async () => {
    native.scale = 1.5
    setDevicePixelRatio(1.5)
    render(<ZoomIndicator />)
    expect((await screen.findByTestId("zoom-indicator")).textContent).toBe("100%")
  })

  it("follows the WebView zoom on resize, rounding to whole percent", async () => {
    native.scale = 2
    setDevicePixelRatio(2)
    render(<ZoomIndicator />)
    expect((await screen.findByTestId("zoom-indicator")).textContent).toBe("100%")
    setDevicePixelRatio(2.799999952316284) // WKWebView pageZoom 1.4 on a 2x display
    await act(async () => { window.dispatchEvent(new Event("resize")) })
    expect(screen.getByTestId("zoom-indicator").textContent).toBe("140%")
    setDevicePixelRatio(1.8)
    await act(async () => { window.dispatchEvent(new Event("resize")) })
    expect(screen.getByTestId("zoom-indicator").textContent).toBe("90%")
  })
})
