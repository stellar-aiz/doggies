// @vitest-environment jsdom
// 画面を開き直した後に、続いている録音を見つけ直して止める（Issue #306）。
// - 起動時に登録済みの全案件を 1 回だけ問い合わせ、見つけた録音を聞き取り中の会議として載せる
// - 同じ録音を二重に載せない（provider の再 render・同じ録音を既に持っている場合）
// - 停止要求を送れなければ表示を残し、理由を出して押し直せる
// - 停止要求を送れても、`shepherd active` から消えるまでは録音の表示を下ろさない（確かめられないときも下ろさない）
// - 別の案件が同じ秒に始めた録音を取り違えない
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { ListenSessionProvider } from "./listen-session-provider"
import { useListenSession } from "@/hooks/useListenSession"
import { ProjectsContext, type ProjectsContextType } from "@/hooks/useProjects"
import type { ActiveRecording, ActiveRecordings } from "@/lib/shepherd"

const listActiveRecordings = vi.fn<(o: { repoRoot: string; projectDirs: string[] }) => Promise<ActiveRecordings>>()
const requestRecordingStop = vi.fn<(o: { repoRoot: string; projectDir: string; sessionTs: string }) => Promise<void>>()
vi.mock("@/lib/shepherd", () => ({
  listActiveRecordings: (o: { repoRoot: string; projectDirs: string[] }) => listActiveRecordings(o),
  requestRecordingStop: (o: { repoRoot: string; projectDir: string; sessionTs: string }) => requestRecordingStop(o),
  runShepherdListen: vi.fn(),
}))
const readMinutes = vi.fn()
vi.mock("@/lib/recording-result", () => ({ readRecordingMinutes: (...args: unknown[]) => readMinutes(...args) }))
const diagnostics: unknown[] = []
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: (f: unknown) => diagnostics.push(f) }))

const TS = "20261217-140004"
const found = (recordings: ActiveRecording[], uncheckedProjectDirs: string[] = []): ActiveRecordings => ({ recordings, uncheckedProjectDirs })
const projects = {
  projects: [{ name: "ProjA", path: "/proj/a" }, { name: "ProjB", path: "/proj/b" }],
  initialLoaded: true,
} as unknown as ProjectsContextType

const wrapper = ({ children }: { children: ReactNode }) => (
  <ProjectsContext.Provider value={projects}>
    <ListenSessionProvider>{children}</ListenSessionProvider>
  </ProjectsContext.Provider>
)

beforeEach(() => {
  listActiveRecordings.mockResolvedValue(found([{ projectDir: "/proj/a", sessionTs: TS, stopRequested: false }]))
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  listActiveRecordings.mockReset()
  requestRecordingStop.mockReset()
  diagnostics.length = 0
  readMinutes.mockReset()
})

it("起動時に全案件を 1 回で問い合わせ、見つけた録音を聞き取り中の会議として 1 件だけ載せる", async () => {
  const { result, rerender } = renderHook(() => useListenSession(), { wrapper })
  await waitFor(() => expect(result.current.liveSession).not.toBeNull())
  rerender()
  expect(listActiveRecordings).toHaveBeenCalledTimes(1)
  expect(listActiveRecordings.mock.calls[0][0].projectDirs).toEqual(["/proj/a", "/proj/b"])
  const live = result.current.liveSession!
  expect(Object.keys(result.current.sessions)).toHaveLength(1)
  expect(live).toMatchObject({ projectDir: "/proj/a", projectName: "ProjA", sessionTs: TS, rediscovered: true, phase: "live" })
  expect(live.startedAt).toBe(new Date(2026, 11, 17, 14, 0, 4).getTime())
  expect(diagnostics).toContainEqual({ event: "listen_session", operation: "shepherd_rediscover", session: TS })
})

it("停止要求を送れなければ録音の表示を残し、理由を出して押し直せる", async () => {
  requestRecordingStop.mockRejectedValueOnce(new Error("Error: listen セッションが見つかりません"))
  const { result } = renderHook(() => useListenSession(), { wrapper })
  await waitFor(() => expect(result.current.liveSession).not.toBeNull())
  const id = result.current.liveSession!.id

  act(() => result.current.stop(id, "end_button"))
  await waitFor(() => expect(result.current.sessions[id].stopRequested).toBe(false))
  expect(result.current.sessions[id].statusLine).toMatchObject({ values: { value0: "Error: listen セッションが見つかりません" } })
  expect(result.current.liveSession?.id).toBe(id)
  expect(requestRecordingStop).toHaveBeenCalledWith({ repoRoot: expect.any(String), projectDir: "/proj/a", sessionTs: TS })

  requestRecordingStop.mockResolvedValueOnce()
  act(() => result.current.stop(id, "end_button"))
  await waitFor(() => expect(requestRecordingStop).toHaveBeenCalledTimes(2))
  expect(result.current.sessions[id].stopRequested).toBe(true)
})

it("停止後の一時エラー・確認不能から復旧し、保存結果なしで終了したら失敗を表示する", async () => {
  requestRecordingStop.mockResolvedValue()
  const { result } = renderHook(() => useListenSession(), { wrapper })
  await waitFor(() => expect(result.current.liveSession).not.toBeNull())
  const id = result.current.liveSession!.id
  vi.useFakeTimers()

  await act(async () => { result.current.stop(id, "end_button") })
  listActiveRecordings.mockRejectedValueOnce(new Error("temporarily unavailable"))
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
  expect(result.current.sessions[id].processExited).toBe(false)
  // まだ録音を畳んでいる。
  listActiveRecordings.mockResolvedValueOnce(found([{ projectDir: "/proj/a", sessionTs: TS, stopRequested: true }]))
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
  expect(result.current.sessions[id]).toMatchObject({ stopRequested: true })
  // 2 回目の確認: 案件を確かめられなかった（一覧は空）。録音が終わったとは言えないので残す。
  listActiveRecordings.mockResolvedValueOnce(found([], ["/proj/a"]))
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
  expect(result.current.sessions[id]).toMatchObject({ stopRequested: true })
  listActiveRecordings.mockResolvedValueOnce(found([{ projectDir: "/proj/a", sessionTs: TS, stopRequested: true, post: { step: "minutes" } }]))
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
  expect(result.current.generatingSessions.map(s => s.id)).toEqual([id])
  // 会議後処理が異常終了し、保存の記録がない。
  listActiveRecordings.mockResolvedValueOnce(found([]))
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
  expect(result.current.sessions[id].errorMsg).toBeTruthy()
  expect(result.current.sessions[id].processExited).toBe(true)
  expect(result.current.generatingSessions).toHaveLength(0)
  expect(listActiveRecordings.mock.calls.at(-1)![0].projectDirs).toEqual(["/proj/a"])
  expect(diagnostics).toContainEqual({ event: "listen_session", operation: "shepherd_rediscover_ended", session: TS })
})

it("再接続した会議を停止後も同じ ID で追い、文字起こし・生成・保存を反映する", async () => {
  requestRecordingStop.mockResolvedValue()
  const { result } = renderHook(() => useListenSession(), { wrapper })
  await waitFor(() => expect(result.current.liveSession).not.toBeNull())
  const id = result.current.liveSession!.id
  const rec = { projectDir: "/proj/a", sessionTs: TS, stopRequested: true }
  vi.useFakeTimers()
  await act(async () => { result.current.stop(id, "end_button") })
  listActiveRecordings.mockResolvedValueOnce(found([{ ...rec, post: { step: "transcription", done: 2, total: 3 } }]))
  await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
  expect(result.current.sessions[id]).toMatchObject({ phase: "post", postProgress: { done: 2 } })
  listActiveRecordings.mockResolvedValueOnce(found([{ ...rec, post: { step: "minutes", done: 3, total: 3, failed: 1 } }]))
  await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
  expect(result.current.sessions[id].postStep).toBe("minutes")
  listActiveRecordings.mockResolvedValueOnce(found([]))
  const minutes = { path: "/proj/a/1_Communication/Minutes/test.md", text: "ok" }
  readMinutes.mockResolvedValueOnce(minutes)
  await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
  expect(result.current.sessions[id]).toMatchObject({ postStep: "done", minutes, processExited: true, postProgress: { failed: 1 } })
})

it("問い合わせに失敗しても画面は壊れず、失敗を残す", async () => {
  listActiveRecordings.mockReset()
  listActiveRecordings.mockRejectedValue(new Error("closed"))
  const { result } = renderHook(() => useListenSession(), { wrapper })
  await waitFor(() => expect(diagnostics).toContainEqual({ event: "listen_session", operation: "shepherd_rediscover_failed" }))
  expect(result.current.sessions).toEqual({})
})

it("別の案件が同じ秒に始めた録音を、別々の会議として載せる", async () => {
  listActiveRecordings.mockResolvedValue(found([
    { projectDir: "/proj/a", sessionTs: TS, stopRequested: false },
    { projectDir: "/proj/b", sessionTs: TS, stopRequested: false },
  ]))
  const { result } = renderHook(() => useListenSession(), { wrapper })
  await waitFor(() => expect(Object.keys(result.current.sessions)).toHaveLength(2))
  expect(Object.values(result.current.sessions).map((s) => s.projectDir).sort()).toEqual(["/proj/a", "/proj/b"])
})
