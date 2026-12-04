// @vitest-environment jsdom
// post_meeting_step_failed（#2204）: 議事録化ジョブ（取り込み #1294 / 再議事録化 #1105）側の
// provider も listen-session-provider と同じ wire を受け、pdf（#2042）/ slack（#2072）の
// soft-fail を warnings として積む。run 自体は minutes_written / エラーで通常どおり終端する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { MinutesJobProvider } from "./minutes-job-provider"
import { useMinutesJob } from "@/hooks/useMinutesJob"
import type { DoggiesEnvelope } from "@/lib/doggies"

const captured: { onEvent: ((e: DoggiesEnvelope) => void) | null } = { onEvent: null }
vi.mock("@/lib/shepherd", () => ({
  runIngest: (options: { onEvent: (e: DoggiesEnvelope) => void }) => {
    captured.onEvent = options.onEvent
    return { cancel: vi.fn() }
  },
  runRegenerateMinutes: (options: { onEvent: (e: DoggiesEnvelope) => void }) => {
    captured.onEvent = options.onEvent
    return { cancel: vi.fn() }
  },
}))

afterEach(() => {
  cleanup()
  captured.onEvent = null
})

const wrapper = ({ children }: { children: ReactNode }) => <MinutesJobProvider>{children}</MinutesJobProvider>

const PROJECT = "/proj/a"

const stepFailedEnvelope = (step: string, error: string) =>
  ({
    event: "post_meeting_step_failed",
    ts: "2026-08-10T13:24:30",
    level: "warn",
    stage: null,
    payload: { step, error },
  }) as DoggiesEnvelope

const minutesWrittenEnvelope = {
  event: "minutes_written",
  ts: "2026-08-10T13:25:12",
  level: "info",
  stage: null,
  payload: { minutes_path: "1_Communication/Minutes/20260812.md", text: "## 議事録" },
} as DoggiesEnvelope

describe("MinutesJobProvider post_meeting_step_failed", () => {
  it("AC-1: step=slack の失敗後に minutes_written が来ても成功として結果へ移り、warn が結果に残る", () => {
    const { result } = renderHook(() => useMinutesJob(), { wrapper })
    act(() =>
      result.current.start({ repoRoot: "/repo", projectDir: PROJECT, target: { kind: "import", filePath: "/x.txt" } })
    )
    act(() => {
      captured.onEvent!(stepFailedEnvelope("slack", "channel_not_found"))
      captured.onEvent!(minutesWrittenEnvelope)
    })

    expect(result.current.jobs[PROJECT]).toBeUndefined() // 完了扱いで jobs から外れる
    expect(result.current.results[PROJECT]?.minutes.name).toBe("20260812.md")
    expect(result.current.results[PROJECT]?.warnings).toEqual([{ step: "slack", error: "channel_not_found" }])
  })

  it("AC-2: step=pdf でも同様に積まれ、未知の step は error 文字列がそのまま入る", () => {
    const { result } = renderHook(() => useMinutesJob(), { wrapper })
    act(() =>
      result.current.start({
        repoRoot: "/repo",
        projectDir: PROJECT,
        target: { kind: "regenerate", sessionTs: "20260801-100000" },
      })
    )
    act(() => {
      captured.onEvent!(stepFailedEnvelope("pdf", "wkhtmltopdf not found"))
      captured.onEvent!(stepFailedEnvelope("mystery", "boom"))
    })

    expect(result.current.jobs[PROJECT]?.warnings).toEqual([
      { step: "pdf", error: "wkhtmltopdf not found" },
      { step: "mystery", error: "boom" },
    ])
  })
})

describe("MinutesJobProvider minutes_written の議事録パス（#2493）", () => {
  it("Windows の絶対パス（\\ 区切り）でも、ファイル名とプロジェクト相対のパスを組み立てる", () => {
    const { result } = renderHook(() => useMinutesJob(), { wrapper })
    act(() =>
      result.current.start({
        repoRoot: "/repo",
        projectDir: PROJECT,
        target: { kind: "regenerate", sessionTs: "20260801-100000" },
      })
    )
    act(() =>
      captured.onEvent!({
        ...minutesWrittenEnvelope,
        payload: { minutes_path: "C:\\Users\\me\\proj\\1_Communication\\Minutes\\20260812.md", text: "## 議事録" },
      } as DoggiesEnvelope)
    )

    expect(result.current.results[PROJECT]?.minutes).toMatchObject({
      name: "20260812.md",
      relPath: "1_Communication/Minutes/20260812.md",
    })
  })
})
