import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { primaryLabel } from "@/components/agent-run-label"
// @vitest-environment jsdom
// #1480 回帰テスト。「外部の記録から議事録を作成」（#1294）と「未議事録の記録の議事録化」
// （#1105）の稼働が、稼働状態の単一観測点（AgentRunsProvider・#1395）へ publish される
// ことを検証する。バグは ShepherdPane が実行状態をローカル state（importRun / regen）に
// しか持たず useRegisterAgentRuns を呼んでいなかった点で、左ペインの Agent 一覧が
// 「稼働中のエージェントはありません」のままになっていた。
//
// 選択ありの useSelectedPaths を要するため shepherd-pane.test.tsx（#1121・選択なし固定）
// とは別ファイルにする。観測は agent-runs-provider.test.tsx の Observer probe と同型。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { DoggiesEnvelope } from "@/lib/doggies"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { useAgentRuns } from "@/hooks/useAgentRuns"
import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"

const PROJECT = "/proj/a"
const TRANSCRIPT = `${PROJECT}/2_Data/transcript.txt`

vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: PROJECT }),
  // 取り込みビューは 📎 選択にちょうど 1 件の対応形式ファイルを要求する（#1294）。
  useSelectedPaths: () => ({ paths: [TRANSCRIPT], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))

vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({ states: { shepherd: { phase: "completed", assets: {} }, husky: { phase: "completed", assets: {} } }, consentGiven: true, giveConsent: vi.fn() }),
}))

vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

// provider の導出経路（listen / ToDo 取込み）は本テストの関心外。空で固定し、登録経路
// （ShepherdPane の publish）だけが一覧に出ることを見る。
vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({ sessions: {}, liveSession: null, start: vi.fn(), stop: vi.fn(), kill: vi.fn(), clear: vi.fn() }),
}))
// 文脈のメンテ（#1872）も AgentRunsProvider の導出元。ここでは走っていない状態で固定する。
vi.mock("@/hooks/useDobermanChat", () => ({
  useDobermanChat: () => ({ jobs: {} }),
}))
vi.mock("@/hooks/useProjects", () => ({ useProjects: () => ({ projects: [{ name: "ProjA", path: PROJECT }] }) }))

// 議事録化の 2 経路（ingest / regenerate-minutes）の CLI 呼び出しを差し替え、onEvent を
// テストから任意のタイミングで撃てるようにする。
const { runIngestMock, runRegenerateMock, listRecordingsMock, emitters } = vi.hoisted(() => {
  const emitters: { onEvent?: (e: DoggiesEnvelope) => void } = {}
  return {
    emitters,
    runIngestMock: vi.fn((options: { onEvent: (e: DoggiesEnvelope) => void }) => {
      emitters.onEvent = options.onEvent
      return { cancel: vi.fn() }
    }),
    runRegenerateMock: vi.fn((options: { onEvent: (e: DoggiesEnvelope) => void }) => {
      emitters.onEvent = options.onEvent
      return { cancel: vi.fn() }
    }),
    listRecordingsMock: vi.fn(async () => [
      { sessionTs: "20260801-100000", minutesRel: null, transcriptRel: "t.txt", lineCount: 3, preview: "録音の冒頭" },
    ]),
  }
})

vi.mock("@/lib/shepherd", () => ({
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: runRegenerateMock,
  runIngest: runIngestMock,
  listRecordings: listRecordingsMock,
  // 開始前カードの言語トグルの既定（#1732）。lib の実定数と同値。
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))

vi.mock("@/lib/project-files", () => ({
  listMinutes: vi.fn(async () => []),
  readProjectFile: vi.fn(async () => ""),
  writeProjectFile: vi.fn(async () => {}),
}))

/**
 * 左ペイン Agent 一覧の代役。`id|犬|補助表記|状態` を 1 行 1 run で書き出す。
 * 経過表示の基点（startedAt）は本文に混ぜず属性で出し、必要なテストだけが読む。
 */
function Observer() {
  const { runs } = useAgentRuns()
  return (
    <ul data-testid="runs">
      {runs.map((r) => (
        <li key={r.id} data-started-at={r.startedAt}>{`${r.id}|${r.agent}|${primaryLabel(r)}|${r.status}`}</li>
      ))}
    </ul>
  )
}

const rows = () => [...screen.getByTestId("runs").children]
const observed = () => rows().map((li) => li.textContent)
const startedAtOf = (index: number) => Number(rows()[index].getAttribute("data-started-at"))

const renderPane = () =>
  render(
    <MinutesJobProvider><PostMeetingExtrasProvider>
    <MinutesCorrectChatProvider>
      <AgentRunsProvider>
        <ShepherdPane />
        <Observer />
      </AgentRunsProvider>
    </MinutesCorrectChatProvider>
    </PostMeetingExtrasProvider></MinutesJobProvider>
  )

/** standby の非同期な一覧取得（listMinutes / listRecordings）を flush する。 */
const settle = () => act(async () => await Promise.resolve())

afterEach(() => {
  cleanup()
  emitters.onEvent = undefined
  vi.clearAllMocks()
})

describe("ShepherdPane の議事録化を Agent 一覧へ publish する（#1480）", () => {
  it("外部の記録の議事録化が稼働中として出て、生成完了で終了（未確認）へ移る", async () => {
    const user = userEvent.setup()
    renderPane()
    await settle()

    // 議事録化を実行する前は一覧は空（ゴースト行を出さない・AC-5）。
    expect(observed()).toEqual([])

    const before = Date.now()
    await user.click(screen.getByRole("button", { name: "外部の記録から議事録を作成" }))
    await user.click(screen.getByRole("button", { name: "議事録化を実行" }))

    expect(runIngestMock).toHaveBeenCalledTimes(1)
    expect(observed()).toEqual([`${PROJECT}::meeting::import|meeting|外部の記録を議事録化中|running`])
    // 経過表示の基点が実際の開始時刻で入る（0 = 開始不明にしない）。
    expect(startedAtOf(0)).toBeGreaterThanOrEqual(before)

    // 議事録が書かれたら publish 集合から落ち、provider が「終了（未確認）」へ移す（#1400）。
    await act(async () => {
      emitters.onEvent?.({
        event: "minutes_written",
        ts: "2026-08-01T09:03:00Z",
        level: "info",
        stage: null,
        payload: { minutes_path: "1_Communication/Minutes/20260801_alpha.md", text: "議事録本文" },
      } as DoggiesEnvelope)
    })

    expect(observed()).toEqual([`${PROJECT}::meeting::import|meeting|外部の記録を議事録化中|finished`])
  })

  it("議事録化が失敗した場合も稼働中から外れる", async () => {
    const user = userEvent.setup()
    renderPane()
    await settle()

    await user.click(screen.getByRole("button", { name: "外部の記録から議事録を作成" }))
    await user.click(screen.getByRole("button", { name: "議事録化を実行" }))
    expect(observed()).toEqual([`${PROJECT}::meeting::import|meeting|外部の記録を議事録化中|running`])

    await act(async () => {
      emitters.onEvent?.({
        event: "post_meeting_failed",
        ts: "2026-08-01T09:01:00Z",
        level: "error",
        stage: null,
        payload: { error: "取り込みに失敗しました" },
      } as DoggiesEnvelope)
    })

    expect(observed()).toEqual([`${PROJECT}::meeting::import|meeting|外部の記録を議事録化中|finished`])
  })

  it("未議事録の記録の再生成も稼働中として出る（#1105 の同型経路）", async () => {
    const user = userEvent.setup()
    renderPane()
    await settle()

    // 左レールの未議事録レールから録音を選び、中央で議事録化を実行する。
    await user.click(screen.getByRole("button", { name: /20260801-100000|08\/01 10:00/ }))
    await user.click(screen.getByRole("button", { name: "議事録化を実行" }))

    expect(runRegenerateMock).toHaveBeenCalledTimes(1)
    expect(observed()).toEqual([`${PROJECT}::meeting::regenerate|meeting|議事録を再生成中|running`])
  })
})

const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>
