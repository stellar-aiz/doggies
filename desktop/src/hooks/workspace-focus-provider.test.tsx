// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { ReactNode } from "react"
import { WorkspaceFocusProvider } from "./workspace-focus-provider"
import { recordProjectOpen } from "@/lib/projects"
import { useWorkspaceFocus } from "./useWorkspaceFocus"

vi.mock("@/lib/projects", () => ({ recordProjectOpen: vi.fn().mockResolvedValue(undefined) }))

const wrapper = ({ children }: { children: ReactNode }) => <WorkspaceFocusProvider>{children}</WorkspaceFocusProvider>

describe("WorkspaceFocusProvider navigation (#2820)", () => {
  it("選択した案件だけを記録し、同じ案件の再選択・拒否された遷移を数えない", async () => {
    vi.mocked(recordProjectOpen).mockClear()
    const view = renderHook(() => useWorkspaceFocus(), { wrapper })
    expect(recordProjectOpen).not.toHaveBeenCalled()
    act(() => view.result.current.selectProject("/proj/a"))
    act(() => view.result.current.selectProject("/proj/a"))
    act(() => view.result.current.registerLeaveGuard(async () => false))
    await act(async () => { await view.result.current.focus("/proj/b", "meeting") })
    expect(vi.mocked(recordProjectOpen).mock.calls.map(([, path]) => path)).toEqual(["/proj/a"])
  })

  it("waits for the editor and applies only the latest destination once", async () => {
    const view = renderHook(() => useWorkspaceFocus(), { wrapper })
    act(() => view.result.current.selectProject("/proj/a"))
    let decide: (allowed: boolean) => void = () => {}
    const guard = vi.fn(() => new Promise<boolean>((resolve) => { decide = resolve }))
    let unregister: () => void = () => {}
    act(() => { unregister = view.result.current.registerLeaveGuard(guard) })

    let first!: Promise<boolean>
    let second!: Promise<boolean>
    act(() => {
      first = view.result.current.focus("/proj/b", "meeting", { kind: "minutes-correction", chatKey: "old.md" })
      second = view.result.current.focus("/proj/c", "meeting", { kind: "minutes-correction", chatKey: "latest.md" })
    })
    expect(view.result.current.projectPath).toBe("/proj/a")
    expect(guard).toHaveBeenCalledTimes(1)
    await act(async () => { decide(true); expect(await first).toBe(false); expect(await second).toBe(true) })
    expect(view.result.current.projectPath).toBe("/proj/c")
    expect(view.result.current.focusRequest).toMatchObject({
      projectPath: "/proj/c", target: { kind: "minutes-correction", chatKey: "latest.md" }, nonce: 1,
    })

    act(() => unregister())
    await act(async () => { expect(await view.result.current.focus("/proj/c", "meeting", { kind: "minutes-correction", chatKey: "latest.md" })).toBe(true) })
    expect(view.result.current.focusRequest?.nonce).toBe(2)
  })

  it("keeps the current project when an editor rejects navigation", async () => {
    const view = renderHook(() => useWorkspaceFocus(), { wrapper })
    act(() => view.result.current.selectProject("/proj/a"))
    act(() => view.result.current.registerLeaveGuard(async () => false))
    await act(async () => {
      expect(await view.result.current.focus("/proj/b", "meeting", { kind: "minutes-correction", chatKey: "b.md" })).toBe(false)
    })
    expect(view.result.current.projectPath).toBe("/proj/a")
    expect(view.result.current.focusRequest).toBeNull()
  })
})
