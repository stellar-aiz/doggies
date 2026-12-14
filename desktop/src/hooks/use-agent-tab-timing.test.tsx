// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, renderHook } from "@testing-library/react"
import type { WorkspaceAgentKind } from "@/components/ai-agent/agents"
import { useAgentTabTiming } from "./use-agent-tab-timing"

const log = vi.hoisted(() => ({ record: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: log.record }))

// 時計とフレームを手で進める（Issue #213 AC-1）。
let now = 0
let frames: Map<number, FrameRequestCallback>
let nextFrame = 1
beforeEach(() => {
  now = 1000
  frames = new Map()
  vi.spyOn(performance, "now").mockImplementation(() => now)
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => { frames.set(nextFrame, cb); return nextFrame++ })
  vi.stubGlobal("cancelAnimationFrame", (id: number) => { frames.delete(id) })
  setVisibility("visible")
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  log.record.mockReset()
  select.mockReset()
})

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state })
}
function flushFrames() {
  const pending = [...frames.values()]
  frames.clear()
  act(() => { for (const cb of pending) cb(now) })
}
const select = vi.fn()
function mount(initial: WorkspaceAgentKind) {
  return renderHook(({ shown }) => useAgentTabTiming(shown, select), { initialProps: { shown: initial } })
}
/** タブ操作: 受付で計測を始め、表示を切り替える。 */
function switchTab(hook: ReturnType<typeof mount>, next: WorkspaceAgentKind) {
  hook.result.current(next)
  hook.rerender({ shown: next })
}

it("records one agent_tab row from the tab press to the frame after the new tab is shown, without waiting for anything else (AC-1)", () => {
  const hook = mount("meeting")
  hook.result.current("plan")
  now += 120
  hook.rerender({ shown: "plan" })
  expect(log.record).not.toHaveBeenCalled()
  now += 30.6
  flushFrames()
  expect(log.record).toHaveBeenCalledTimes(1)
  expect(log.record).toHaveBeenCalledWith({ event: "agent_tab", from: "meeting", to: "plan", duration_ms: 151 })
})

it("does not record the first view, a remount, reselecting the same tab or a change that was not a tab press (AC-2)", () => {
  const hook = mount("meeting")
  flushFrames()
  hook.unmount()
  const again = mount("work")
  flushFrames()
  again.result.current("work")
  again.rerender({ shown: "work" })
  flushFrames()
  again.rerender({ shown: "meeting" }) // 例: 案件の切替えで表示対象から外れた
  flushFrames()
  expect(log.record).not.toHaveBeenCalled()
})

it("discards a measurement overwritten by another press, hidden, or destroyed before its frame, and keeps each completed switch (AC-2)", () => {
  const hook = mount("meeting")
  // 上書き: 1 回目の描画前に 2 回目を押した → 2 回目だけ残る
  switchTab(hook, "work")
  now += 10
  switchTab(hook, "plan")
  now += 5
  flushFrames()
  expect(log.record.mock.calls).toEqual([[{ event: "agent_tab", from: "work", to: "plan", duration_ms: 5 }]])

  // 非表示: 描画が止まった計測は捨てる
  switchTab(hook, "meeting")
  setVisibility("hidden")
  act(() => { document.dispatchEvent(new Event("visibilitychange")) })
  setVisibility("visible")
  now += 5000
  flushFrames()
  expect(log.record).toHaveBeenCalledTimes(1)

  // 表示の変化がタブ操作の結果と違う（選択が表示対象外で別の犬になった）
  hook.result.current("work")
  hook.rerender({ shown: "meeting" })
  flushFrames()
  expect(log.record).toHaveBeenCalledTimes(1)

  // 連続操作: 完了した切替えだけが各 1 行
  switchTab(hook, "work")
  now += 7
  flushFrames()
  switchTab(hook, "plan")
  now += 9
  flushFrames()
  expect(log.record.mock.calls.slice(1)).toEqual([
    [{ event: "agent_tab", from: "meeting", to: "work", duration_ms: 7 }],
    [{ event: "agent_tab", from: "work", to: "plan", duration_ms: 9 }],
  ])

  // 破棄: 描画前に画面が消えたら残さない
  switchTab(hook, "meeting")
  hook.unmount()
  expect(frames.size).toBe(0)
  expect(log.record).toHaveBeenCalledTimes(3)
})

it("lets the switch and the next switch happen when timing or logging fails (AC-8)", () => {
  const hook = mount("meeting")
  log.record.mockImplementationOnce(() => { throw new Error("log") })
  switchTab(hook, "work")
  expect(() => flushFrames()).not.toThrow()
  expect(hook.result.current).toBeTypeOf("function")

  vi.stubGlobal("requestAnimationFrame", () => { throw new Error("frame") })
  expect(() => switchTab(hook, "plan")).not.toThrow()
  vi.spyOn(performance, "now").mockImplementationOnce(() => { throw new Error("clock") })
  hook.result.current("work")
  hook.rerender({ shown: "plan" })
  expect(select.mock.calls.map(([k]) => k)).toEqual(["work", "plan", "work"])

  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => { frames.set(nextFrame, cb); return nextFrame++ })
  switchTab(hook, "meeting")
  now += 4
  flushFrames()
  expect(log.record).toHaveBeenLastCalledWith({ event: "agent_tab", from: "plan", to: "meeting", duration_ms: 4 })
})
