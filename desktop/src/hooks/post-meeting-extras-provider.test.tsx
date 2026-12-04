// @vitest-environment jsdom
// 会議後に作るもの（#2544）: 議事録の処理が始まったら選択を出し、議事録ができた時点で決める。
// 既定のままなら操作は要らず、× で閉じたら作らない。既定は図解も PDF も OFF（#2572）なので、
// 触らなければ議事録だけで終わる。会議（listen）と作り直し・取り込みの両方を通す。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"

import { ListenSessionProvider } from "./listen-session-provider"
import { MinutesJobProvider } from "./minutes-job-provider"
import { PostMeetingExtrasProvider } from "./post-meeting-extras-provider"
import { useListenSession } from "@/hooks/useListenSession"
import { useMinutesJob } from "@/hooks/useMinutesJob"
import { usePostMeetingExtras } from "@/hooks/usePostMeetingExtras"
import type { AppDiagnostic } from "@/lib/app-log"
import type { DoggiesEnvelope } from "@/lib/doggies"

type Handlers = { onEvent: (e: DoggiesEnvelope) => void; onClose: (r?: unknown) => void; onError?: (e: unknown) => void; onBackendResolved?: (backend: 'claude' | 'codex') => void }

const listen: { current: Handlers | null } = { current: null }
const job: { current: Handlers | null } = { current: null }
const extrasRuns: (Handlers & { steps: string[]; sessionTs: string; minutesRel: string; backend?: 'claude' | 'codex' })[] = []
const diagnostics: AppDiagnostic[] = []

vi.mock("@/lib/shepherd", () => ({
  runShepherdListen: (options: Handlers) => {
    listen.current = options
    return { stop: vi.fn(), kill: vi.fn() }
  },
  runRegenerateMinutes: (options: Handlers) => {
    job.current = options
    return { cancel: vi.fn() }
  },
  runIngest: (options: Handlers) => {
    job.current = options
    return { cancel: vi.fn() }
  },
  listPostMeetingExtras: () =>
    Promise.resolve([
      { name: "pdf", label: "PDF 版も作成", defaultChecked: false },
      { name: "meeting_diagram", label: "会議の図解を作成", defaultChecked: false },
    ]),
  runPostMeetingExtras: (options: Handlers & { steps: string[]; sessionTs: string; minutesRel: string; backend?: 'claude' | 'codex' }) => {
    extrasRuns.push(options)
    return { cancel: vi.fn() }
  },
}))
vi.mock("@/lib/app-log", () => ({
  recordAppDiagnostic: (fields: AppDiagnostic) => diagnostics.push(fields),
}))

afterEach(() => {
  cleanup()
  listen.current = null
  job.current = null
  extrasRuns.length = 0
  diagnostics.length = 0
})

const wrapper = ({ children }: { children: ReactNode }) => (
  <ListenSessionProvider>
    <MinutesJobProvider>
      <PostMeetingExtrasProvider>{children}</PostMeetingExtrasProvider>
    </MinutesJobProvider>
  </ListenSessionProvider>
)

const PROJECT = "/proj/a"
const TS = "20261019-160000"

const envelope = (event: string, payload: object, level = "info") =>
  ({ event, ts: "2026-10-19T16:30:00", level, stage: null, payload }) as unknown as DoggiesEnvelope

const postStarted = envelope("post_meeting_started", { steps: ["minutes"], session_ts: TS })
const minutesWritten = envelope("minutes_written", {
  minutes_path: `${PROJECT}/1_Communication/Minutes/20261019_1600_定例.md`,
  text: "要約",
})

function useAll() {
  return { listen: useListenSession(), jobs: useMinutesJob(), extras: usePostMeetingExtras() }
}

async function startMeeting() {
  const hook = renderHook(() => useAll(), { wrapper })
  act(() => hook.result.current.listen.start({ repoRoot: "/repo", projectDir: PROJECT, projectName: "a" }))
  act(() => listen.current!.onEvent(postStarted))
  // 項目（--list）が読めて初期チェックが入るまで待つ。
  await waitFor(() => {
    const cur = hook.result.current.extras.extras[PROJECT]
    expect(cur?.phase === "selecting" && cur.catalog !== null).toBe(true)
  })
  return hook
}

describe("PostMeetingExtrasProvider", () => {
  it('会議で確定した backend を直後の追加成果物へ渡す', async () => {
    const { result } = await startMeeting()
    act(() => listen.current!.onBackendResolved?.('codex'))
    act(() => result.current.extras.toggle(PROJECT, 'meeting_diagram'))
    act(() => listen.current!.onEvent(minutesWritten))
    expect(extrasRuns[0]?.backend).toBe('codex')
  })
  it("AC-1: 議事録の処理が始まると選択が出て、図解も PDF も初めはチェックされていない", async () => {
    const { result } = await startMeeting()
    const cur = result.current.extras.extras[PROJECT]
    expect(cur).toMatchObject({ phase: "selecting", sessionTs: TS, source: "meeting", checked: [] })
    expect(diagnostics).toContainEqual({ event: "post_meeting_extras", extras_action: "shown", extras_source: "meeting" })
    expect(extrasRuns).toEqual([])
  })

  it("AC-2: 触らずに議事録ができたら、何も起動せずに選択を閉じ、作らなかった理由を残す", async () => {
    const { result } = await startMeeting()
    act(() => listen.current!.onEvent(minutesWritten))

    expect(extrasRuns).toEqual([])
    expect(result.current.extras.extras[PROJECT]).toBeUndefined()
    expect(diagnostics).toContainEqual(
      expect.objectContaining({ extras_action: "decided", extras_decision: "untouched", extras_steps: [] })
    )
    expect(diagnostics).toContainEqual(
      expect.objectContaining({ extras_action: "skipped", extras_reason: "nothing_selected" })
    )
  })

  it("AC-4: 図解にチェックを入れて議事録ができたら、図解だけで起動する", async () => {
    const { result } = await startMeeting()
    act(() => result.current.extras.toggle(PROJECT, "meeting_diagram"))
    act(() => listen.current!.onEvent(minutesWritten))

    expect(extrasRuns).toHaveLength(1)
    expect(extrasRuns[0]).toMatchObject({
      steps: ["meeting_diagram"],
      sessionTs: TS,
      minutesRel: "1_Communication/Minutes/20261019_1600_定例.md",
    })
  })

  it("#2493: Windows の絶対パス（\\ 区切り）で議事録ができても、プロジェクト相対のパスで起動する", async () => {
    const { result } = await startMeeting()
    act(() => result.current.extras.toggle(PROJECT, "meeting_diagram"))
    act(() =>
      listen.current!.onEvent(
        envelope("minutes_written", {
          minutes_path: "C:\\Users\\me\\proj\\1_Communication\\Minutes\\20261019_1600_定例.md",
          text: "要約",
        })
      )
    )

    expect(extrasRuns).toHaveLength(1)
    expect(extrasRuns[0].minutesRel).toBe("1_Communication/Minutes/20261019_1600_定例.md")
  })

  it("AC-3 / AC-15: 実行で確定したあとに議事録ができると、確定した項目で 1 回だけ起動する", async () => {
    const { result } = await startMeeting()
    act(() => result.current.extras.toggle(PROJECT, "meeting_diagram"))
    act(() => result.current.extras.toggle(PROJECT, "pdf"))
    act(() => result.current.extras.confirm(PROJECT))
    expect(result.current.extras.extras[PROJECT]).toMatchObject({ phase: "queued", steps: ["meeting_diagram", "pdf"] })

    act(() => listen.current!.onEvent(minutesWritten))
    act(() => listen.current!.onClose({ code: 0, signal: null }))

    expect(extrasRuns).toHaveLength(1)
    expect(extrasRuns[0].steps).toEqual(["meeting_diagram", "pdf"])
    expect(diagnostics).toContainEqual(expect.objectContaining({ extras_action: "decided", extras_decision: "confirmed" }))
  })

  it("チェックを変えて実行を押さないまま議事録ができたら、その時点のチェックで起動する", async () => {
    const { result } = await startMeeting()
    act(() => result.current.extras.toggle(PROJECT, "pdf"))
    act(() => listen.current!.onEvent(minutesWritten))

    expect(extrasRuns[0].steps).toEqual(["pdf"])
    expect(diagnostics).toContainEqual(
      expect.objectContaining({ extras_action: "decided", extras_decision: "modified_unconfirmed" })
    )
  })

  it("AC-14: × で閉じたら、議事録ができても起動しない", async () => {
    const { result } = await startMeeting()
    act(() => result.current.extras.dismiss(PROJECT))
    act(() => listen.current!.onEvent(minutesWritten))

    expect(extrasRuns).toEqual([])
    expect(result.current.extras.extras[PROJECT]).toBeUndefined()
    expect(diagnostics).toContainEqual(expect.objectContaining({ extras_action: "decided", extras_decision: "dismissed" }))
  })

  it("AC-6: 議事録が失敗したら起動せず、作らなかった理由を残す", async () => {
    const { result } = await startMeeting()
    act(() => listen.current!.onEvent(envelope("post_meeting_failed", { error: "boom" }, "error")))

    expect(extrasRuns).toEqual([])
    expect(result.current.extras.extras[PROJECT]).toMatchObject({ phase: "skipped", reason: "minutes_not_written" })
    expect(diagnostics).toContainEqual(
      expect.objectContaining({ extras_action: "skipped", extras_reason: "minutes_not_written" })
    )
  })

  it("AC-7: 作成中の進み具合と失敗を積み、終わったら finished にする", async () => {
    const { result } = await startMeeting()
    act(() => result.current.extras.toggle(PROJECT, "meeting_diagram"))
    act(() => listen.current!.onEvent(minutesWritten))
    const run = extrasRuns[0]
    expect(result.current.extras.extras[PROJECT]).toMatchObject({ phase: "running", progress: { meeting_diagram: "pending" } })

    act(() => run.onEvent(envelope("post_meeting_step_started", { step: "meeting_diagram" })))
    expect(result.current.extras.extras[PROJECT]).toMatchObject({ progress: { meeting_diagram: "running" } })

    act(() => {
      run.onEvent(envelope("post_meeting_step_failed", { step: "meeting_diagram", error: "forbidden_tag" }, "warn"))
      run.onEvent(envelope("post_meeting_extras_finished", { results: { meeting_diagram: "failed" } }))
      run.onClose({ code: 1, signal: null })
    })
    expect(result.current.extras.extras[PROJECT]).toMatchObject({
      phase: "finished",
      progress: { meeting_diagram: "failed" },
      warnings: [{ step: "meeting_diagram", error: "forbidden_tag" }],
    })
    // 議事録の表示は成功のまま（会議のセッションは議事録を持っている）。
    expect(Object.values(result.current.listen.sessions).find((s) => s.projectDir === PROJECT)?.minutes?.path).toContain("20261019_1600_定例.md")
  })

  it("結果が届かないまま処理が終わった項目は失敗として見せる", async () => {
    const { result } = await startMeeting()
    act(() => result.current.extras.toggle(PROJECT, "meeting_diagram"))
    act(() => listen.current!.onEvent(minutesWritten))
    act(() => extrasRuns[0].onClose({ code: null, signal: 9 }))

    const cur = result.current.extras.extras[PROJECT]
    expect(cur).toMatchObject({ phase: "finished", progress: { meeting_diagram: "failed" } })
  })

  it("AC-8: 議事録の作り直しでも選択が出て、議事録ができたら起動する", async () => {
    const { result } = renderHook(() => useAll(), { wrapper })
    act(() =>
      result.current.jobs.start({ repoRoot: "/repo", projectDir: PROJECT, target: { kind: "regenerate", sessionTs: TS } })
    )
    act(() => job.current!.onEvent(postStarted))
    await waitFor(() => {
      const cur = result.current.extras.extras[PROJECT]
      expect(cur?.phase === "selecting" && cur.catalog !== null).toBe(true)
    })
    expect(result.current.extras.extras[PROJECT]).toMatchObject({ source: "regenerate", checked: [] })
    act(() => result.current.extras.toggle(PROJECT, "meeting_diagram"))

    act(() => job.current!.onEvent(envelope("minutes_written", { minutes_path: "x/1_Communication/Minutes/m.md", text: "" })))

    expect(extrasRuns).toHaveLength(1)
    expect(extrasRuns[0]).toMatchObject({ steps: ["meeting_diagram"], sessionTs: TS, minutesRel: "1_Communication/Minutes/m.md" })
  })

  it("AC-8: 取り込みは post_meeting_started で初めて session を知り、そこで選択を出す", async () => {
    const { result } = renderHook(() => useAll(), { wrapper })
    act(() =>
      result.current.jobs.start({ repoRoot: "/repo", projectDir: PROJECT, target: { kind: "import", filePath: "/x.wav" } })
    )
    expect(result.current.extras.extras[PROJECT]).toBeUndefined()
    act(() => job.current!.onEvent(postStarted))
    await waitFor(() => expect(result.current.extras.extras[PROJECT]).toMatchObject({ source: "import" }))
  })

  it("議事録化を止めたら、選択は作らずに閉じる", async () => {
    const { result } = renderHook(() => useAll(), { wrapper })
    act(() =>
      result.current.jobs.start({ repoRoot: "/repo", projectDir: PROJECT, target: { kind: "regenerate", sessionTs: TS } })
    )
    act(() => job.current!.onEvent(postStarted))
    await waitFor(() => expect(result.current.extras.extras[PROJECT]?.phase).toBe("selecting"))
    act(() => result.current.jobs.cancel(PROJECT))

    expect(extrasRuns).toEqual([])
    expect(result.current.extras.extras[PROJECT]).toMatchObject({ phase: "skipped", reason: "minutes_not_written" })
  })
})
