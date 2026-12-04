// @vitest-environment jsdom
// #3636 AC9: 古い世代の応答は反映もレディの記録もしない。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"

const { listMock, appLogMock } = vi.hoisted(() => ({
  listMock: vi.fn(),
  appLogMock: vi.fn<(line: string) => Promise<void>>(async () => {}),
}))
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({ onFocusChanged: async () => () => {} }),
}))
vi.mock("@/lib/app-log", () => ({ appendAppLog: appLogMock }))
vi.mock("@/lib/project-files", () => ({ listMinutesDir: listMock }))

import { useMinutesTree } from "@/hooks/use-minutes-tree"
import { MINUTES_ROOT } from "@/lib/project-paths"

type View = { folders: string[]; minutes: { name: string }[] }
const deferred = () => {
  let resolve!: (v: View) => void
  const promise = new Promise<View>((r) => { resolve = r })
  return { promise, resolve }
}
const view = (...names: string[]): View => ({ folders: [], minutes: names.map((name) => ({ name })) })
const readyLogs = () => appLogMock.mock.calls.map((c) => c[0]).filter((l) => l.includes("outcome=ready"))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  listMock.mockReset()
})

describe("useMinutesTree: 古い世代の応答", () => {
  it("再読込を始めた後に届いた前の世代の応答は捨て、新しい世代だけを反映する", async () => {
    const first = deferred()
    const second = deferred()
    listMock.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const { result } = renderHook(() => useMinutesTree("/p", {}, true))
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(1))

    act(() => result.current.refresh("manual"))
    await act(async () => { first.resolve(view("old")) })

    expect(result.current.dirs.get(MINUTES_ROOT)).toBeUndefined()
    expect(readyLogs()).toHaveLength(0)

    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2))
    await act(async () => { second.resolve(view("new")) })
    await waitFor(() => expect(result.current.dirs.get(MINUTES_ROOT)).toMatchObject({ status: "ready", minutes: [{ name: "new" }] }))
    expect(readyLogs()).toHaveLength(1)
  })

  it("A→B→A と替えた後に届いた最初の A の応答は反映しない", async () => {
    const firstA = deferred()
    const secondA = deferred()
    listMock.mockImplementation((dir: string) => {
      if (dir === "/b") return new Promise<View>(() => {})
      return listMock.mock.calls.filter((c) => c[0] === "/a").length === 1 ? firstA.promise : secondA.promise
    })
    const { result, rerender } = renderHook(({ dir }) => useMinutesTree(dir, {}, true), { initialProps: { dir: "/a" } })
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(1))
    rerender({ dir: "/b" })
    rerender({ dir: "/a" })

    await act(async () => { firstA.resolve(view("stale-a")) })
    expect(result.current.dirs.get(MINUTES_ROOT)).toBeUndefined()
    expect(readyLogs()).toHaveLength(0)

    await waitFor(() => expect(listMock.mock.calls.filter((c) => c[0] === "/a")).toHaveLength(2))
    await act(async () => { secondA.resolve(view("fresh-a")) })
    await waitFor(() => expect(result.current.dirs.get(MINUTES_ROOT)).toMatchObject({ minutes: [{ name: "fresh-a" }] }))
    expect(readyLogs()).toHaveLength(1)
  })

  it("閉じたフォルダの子孫は再読込で読まない", async () => {
    const sub = `${MINUTES_ROOT}/sub`
    listMock.mockImplementation(async (_dir: string, rel: string) =>
      rel === MINUTES_ROOT ? { folders: [sub], minutes: [] } : view("m"))
    const { result } = renderHook(() => useMinutesTree("/p", {}, true))
    await waitFor(() => expect(result.current.dirs.get(MINUTES_ROOT)?.status).toBe("ready"))

    act(() => result.current.toggle(sub))
    await waitFor(() => expect(result.current.dirs.get(sub)?.status).toBe("ready"))
    act(() => result.current.toggle(sub))
    listMock.mockClear()

    act(() => result.current.refresh("manual"))
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(1))
    expect(listMock).toHaveBeenCalledWith("/p", MINUTES_ROOT)
  })
})
