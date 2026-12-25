// @vitest-environment jsdom
// 稼働状態の単一観測点（#1395）。左ペインの Agent 一覧が読む runs が
// - 登録元のアンマウントで確実に消える（幽霊エントリが残らない・AC-10）
// - 同一プロジェクト・同一犬の複数実行を別行として保つ（id 衝突なし・AC-11）
// - 既存 provider（listen / 議事録化）由来の稼働も同じ一覧に出る
// ことを検証する。projects レジストリは表示名の解決にだけ使う。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, renderHook, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { ReactNode } from "react"
import { AgentRunsProvider } from "./agent-runs-provider"
import { completionCopy, primaryLabel } from "@/components/agent-run-label"
import { useAgentRuns, useRegisterAgentRuns, type AgentRunInput } from "@/hooks/useAgentRuns"
import type { ListenSession } from "@/hooks/useListenSession"
import type { MinutesJob } from "@/hooks/useMinutesJob"
import type { PostMeetingExtras } from "@/hooks/usePostMeetingExtras"
import type { DobermanJob } from "@/lib/doberman-jobs"
import type { MinutesCorrectChat } from "@/hooks/useMinutesCorrectChat"
import type { DobermanAutoPatrolJob } from "@/hooks/useDobermanChat"

// 既存 provider は state だけを差し替えたいので、hook 単位でモックする。
const listenMock = { clear: vi.fn(), current: {} as Record<string, ListenSession> }
const notification = vi.hoisted(() => ({ enabled: false, send: vi.fn() }))
vi.mock("@/hooks/useCompletionNotifications", () => ({
  useCompletionNotifications: () => ({ enabled: notification.enabled }),
  sendCompletionNotification: notification.send,
}))
const minutesJobsMock = { current: {} as Record<string, MinutesJob> }
vi.mock("@/hooks/useListenSession", () => ({
  useListenSession: () => ({ sessions: listenMock.current, clear: listenMock.clear }),
}))
vi.mock("@/hooks/useMinutesJob", () => ({
  useMinutesJob: () => ({ jobs: minutesJobsMock.current }),
}))
const extrasMock = { current: {} as Record<string, PostMeetingExtras> }
vi.mock("@/hooks/usePostMeetingExtras", () => ({
  usePostMeetingExtras: () => ({ extras: extrasMock.current }),
}))
const dobermanMock = { current: {} as Record<string, DobermanJob> }
const autoPatrolMock = { current: {} as Record<string, DobermanAutoPatrolJob> }
vi.mock("@/hooks/useDobermanChat", () => ({
  useDobermanChat: () => ({ jobs: dobermanMock.current, autoPatrols: autoPatrolMock.current }),
}))
// 議事録メンテ（#1999）も導出元。conversationId は実装と同じ綴りを再現する（消費側が
// 会話 ID からプロジェクトパスを切り出すため）。
const correctMock = { current: {} as Record<string, MinutesCorrectChat> }
vi.mock("@/hooks/useMinutesCorrectChat", () => ({
  useMinutesCorrectChat: () => ({ chats: correctMock.current }),
  conversationId: ({ projectDir, chatKey }: { projectDir: string; chatKey: string }) => `${projectDir}::${chatKey}`,
}))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({ projects: [{ name: "ProjA", path: "/proj/a" }] }),
}))

afterEach(() => {
  cleanup()
  listenMock.clear.mockClear()
  listenMock.current = {}
  minutesJobsMock.current = {}
  dobermanMock.current = {}
  autoPatrolMock.current = {}
  correctMock.current = {}
  notification.enabled = false
  notification.send.mockClear()
})

const dobermanJob = (projectDir: string, status: 'streaming' | 'completed'): DobermanJob => ({
  jobId: `${projectDir}::plan::chat`, projectDir, chatKey: 'key', generation: 1, revision: 1, connection: 'ready', canSend: true, ended: false,
  turns: [{ turnKey: 'turn', prompt: '更新して', text: '', status, startedAt: 600, receivedAt: 600, sent: true, stopRequested: false }],
})
const wrapper = ({ children }: { children: ReactNode }) => <AgentRunsProvider>{children}</AgentRunsProvider>

/** 指定の run 集合を publish するだけの登録元コンポーネント。 */
function Publisher({ runs }: { runs: AgentRunInput[] }) {
  useRegisterAgentRuns(runs)
  return null
}

/**
 * 観測結果を DOM へ書き出す消費側（`id|表示名|犬|補助表記|状態` を 1 行 1 run で並べる）。
 * 終了行を消す導線（#1400）も検証したいので、行ごとに dismiss ボタンを添える。
 */
function Observer() {
  const { runs, dismiss } = useAgentRuns()
  return (
    <ul data-testid="runs">
      {runs.map((r) => (
        <li key={r.id}>
          <span>{`${r.id}|${r.projectName}|${r.agent}|${r.meeting?.step ?? r.detail ?? r.activity ?? ""}|${r.status}`}</span>
          <button onClick={() => dismiss(r.id)}>{`dismiss ${r.id}`}</button>
        </li>
      ))}
    </ul>
  )
}

const observed = () =>
  [...screen.getByTestId("runs").children].map((li) => li.querySelector("span")?.textContent)

const run = (id: string, overrides: Partial<AgentRunInput> = {}): AgentRunInput => ({
  id,
  projectPath: "/proj/a",
  agent: "work",
  startedAt: 1000,
  ...overrides,
})

describe("AgentRunsProvider（#1395）", () => {
  it("稼働が無ければ一覧は空", () => {
    const { result } = renderHook(() => useAgentRuns(), { wrapper })
    expect(result.current.runs).toEqual([])
  })

  it("登録した run が一覧に出て、登録元のアンマウントで稼働中ではなくなる（#1395 AC-10 の後継）", async () => {
    const view = render(
      <AgentRunsProvider>
        <Publisher runs={[run("/proj/a::work::s1", { detail: "分析中" })]} />
        <Observer />
      </AgentRunsProvider>
    )

    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work|分析中|running"])

    // 登録元だけを外す（消費側は残す）と、その source の run は稼働中から外れる。#1400 以降は
    // 消えるのではなく「終了（未確認）」として残るので、点滅し続ける幽霊エントリにはならず、
    // かつ中断された依頼の痕跡も失われない。
    view.rerender(
      <AgentRunsProvider>
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work|分析中|finished"])

    // クリック相当（dismiss）で一覧から外れる。
    await userEvent.click(screen.getByRole("button", { name: "dismiss /proj/a::work::s1" }))
    expect(observed()).toEqual([])
  })

  it("聞き取り中・議事録生成中のセッションを情報収集AI の稼働として出す（1 セッション = 1 run）", () => {
    const base = {
      projectName: "ProjA",
      liveStatus: "listening" as const,
      statusLine: null,
      errorMsg: null,
      transcript: [],
      rootQuestion: null,
      stopRequested: false,
      minutes: null,
      processExited: false,
      warnings: [],
    }
    listenMock.current = {
      "listen-1": { ...base, id: "listen-1", projectDir: "/proj/a", phase: "live", startedAt: 100 },
      "listen-2": { ...base, id: "listen-2", projectDir: "/proj/b", phase: "post", startedAt: 200 },
      // 同じプロジェクトで後処理中の前の会議（#3474）は、会議ごとに別の行になる。
      "listen-3": { ...base, id: "listen-3", projectDir: "/proj/a", phase: "post", startedAt: 50 },
    }
    const view = render(<AgentRunsProvider><Observer /></AgentRunsProvider>)

    expect(observed()).toEqual([
      "/proj/a::meeting::listen-3|ProjA|meeting|recording|running",
      "/proj/a::meeting::listen-1|ProjA|meeting|listening|running",
      // レジストリに無いプロジェクトはフォルダ名へフォールバックする
      "/proj/b::meeting::listen-2|b|meeting|recording|running",
    ])
    listenMock.current = {
      ...listenMock.current,
      "listen-3": { ...listenMock.current["listen-3"], errorMsg: "生成エラー" },
    }
    view.rerender(<AgentRunsProvider><Observer /></AgentRunsProvider>)
    expect(observed()).toEqual([
      "/proj/a::meeting::listen-1|ProjA|meeting|listening|running",
      "/proj/b::meeting::listen-2|b|meeting|recording|running",
      "/proj/a::meeting::listen-3|ProjA|meeting|done|failed",
    ])
  })

  it("履歴の上限を超えたら最古の会議だけを解放する", () => {
    const meetings: ListenSession[] = Array.from({ length: 21 }, (_, index) => ({
      id: `listen-${index}`, projectDir: "/proj/a", projectName: "ProjA", startedAt: index,
      phase: "post", liveStatus: "listening", statusLine: null, errorMsg: null, transcript: [],
      rootQuestion: null, stopRequested: true, backgrounded: true, minutes: null, processExited: false, warnings: [],
    }))
    listenMock.current = Object.fromEntries(meetings.map(s => [s.id, s]))
    const view = render(<AgentRunsProvider><Observer /></AgentRunsProvider>)
    listenMock.current = Object.fromEntries(meetings.map(s =>
      [s.id, { ...s, processExited: true, errorMsg: "生成失敗" }]))
    view.rerender(<AgentRunsProvider><Observer /></AgentRunsProvider>)
    expect(observed()).toHaveLength(20)
    expect(listenMock.clear).toHaveBeenCalledExactlyOnceWith("listen-0")
  })

  it("議事録化ジョブを情報収集AI の稼働として出す（失敗して残っているジョブは出さない・#1655）", () => {
    minutesJobsMock.current = {
      "/proj/a": {
        target: { kind: "import", filePath: "/proj/a/2_Data/t.txt" },
        startedAt: 300,
        status: "running",
        warnings: [],
      },
      "/proj/b": {
        target: { kind: "regenerate", sessionTs: "20260801-100000" },
        startedAt: 400,
        status: "running",
        warnings: [],
      },
      "/proj/c": {
        target: { kind: "import", filePath: "/proj/c/t.txt" },
        startedAt: 500,
        status: "failed",
        error: "×",
        warnings: [],
      },
    }
    render(
      <AgentRunsProvider>
        <Observer />
      </AgentRunsProvider>
    )

    expect(observed()).toEqual([
      "/proj/a::meeting::import|ProjA|meeting|importing-minutes|running",
      "/proj/b::meeting::regenerate|b|meeting|regenerating-minutes|running",
    ])
  })

  it("文脈メンテ中のドーベルマンを文脈整備AI（plan）の稼働として出す（#1947。思考中でなければ出さない）", () => {
    dobermanMock.current = {
      "/proj/a": dobermanJob("/proj/a", "streaming"),
      "/proj/b": dobermanJob("/proj/b", "completed"),
    }
    render(
      <AgentRunsProvider>
        <Observer />
      </AgentRunsProvider>
    )

    expect(observed()).toEqual(["/proj/a::plan::chat|ProjA|plan|maintaining-context|running"])
  })

  it("文脈メンテの会話の題名が届いていれば、固定表記の代わりに detail へ載る（#1963）", () => {
    dobermanMock.current = {
      "/proj/a": { ...dobermanJob("/proj/a", "streaming"), title: "山田部長の追加" },
    }
    render(
      <AgentRunsProvider>
        <Observer />
      </AgentRunsProvider>
    )

    expect(observed()).toEqual(["/proj/a::plan::chat|ProjA|plan|山田部長の追加|running"])
  })

  it("#3435: every patrol row opens Doberman's home, after it finishes and from its notification (AC-7)", async () => {
    notification.enabled = true
    const a = { ...dobermanJob('/proj/a', 'streaming'), chatKey: 'a', jobId: 'a' }
    dobermanMock.current = { a }
    // 手動の整備も一括の 1 行だけ（#236）。対象ごとの行は出さない。
    autoPatrolMock.current = { "/proj/a": { status: "running", startedAt: 700, manual: true } }
    const view = renderHook(() => useAgentRuns(), { wrapper })
    expect(view.result.current.runs.map(r => [r.id, r.target])).toEqual([
      ['a', { kind: 'thread', chatId: 'a' }],
      ['/proj/a::plan::auto-patrol', { kind: 'home' }],
    ])
    autoPatrolMock.current = {}
    view.rerender()
    expect(view.result.current.runs.find(r => r.id === '/proj/a::plan::auto-patrol')).toMatchObject({ status: 'finished', target: { kind: 'home' } })
    expect(view.result.current.runs.find(r => r.id === 'a')?.target).toEqual({ kind: 'thread', chatId: 'a' })
    await waitFor(() => expect(notification.send).toHaveBeenCalledWith(expect.objectContaining({
      id: '/proj/a::plan::auto-patrol', target: { kind: 'home' },
    })))
  })

  it("#3489 AC-7: 自動整備は停止を待つ間も「自動で整備中」の行で、ホームを開く。終わると終了の行に移る", () => {
    autoPatrolMock.current = { "/proj/a": { status: "stopping", startedAt: 700 } }
    const view = renderHook(() => useAgentRuns(), { wrapper })
    expect(view.result.current.runs.map(r => [r.id, r.activity, r.target, r.status])).toEqual([
      ["/proj/a::plan::auto-patrol", "tidying-all", { kind: "home" }, "running"],
    ])
    expect(primaryLabel(view.result.current.runs[0])).toBe("自動で整備中")
    autoPatrolMock.current = {}
    view.rerender()
    expect(view.result.current.runs.map(r => [r.id, r.status])).toEqual([["/proj/a::plan::auto-patrol", "finished"]])
  })

  it("Issue #369 AC-3/AC-4: 自動整備だけに自動の印が付き、終了行にも残る。手動の整備には付かない", () => {
    autoPatrolMock.current = {
      "/proj/a": { status: "running", startedAt: 700 },
      "/proj/b": { status: "running", startedAt: 800, manual: true },
    }
    const view = renderHook(() => useAgentRuns(), { wrapper })
    expect(view.result.current.runs.map(r => [r.projectPath, r.automatic])).toEqual([["/proj/a", true], ["/proj/b", undefined]])
    autoPatrolMock.current = { "/proj/b": { status: "running", startedAt: 800, manual: true } }
    view.rerender()
    expect(view.result.current.runs.map(r => [r.projectPath, r.status, r.automatic])).toEqual([
      ["/proj/b", "running", undefined],
      ["/proj/a", "finished", true],
    ])
  })

  it("keeps each Doberman conversation destination after completion and in its notification", async () => {
    notification.enabled = true
    const a = { ...dobermanJob('/proj/a', 'streaming'), chatKey: 'a', jobId: 'a' }
    const b = { ...dobermanJob('/proj/b', 'streaming'), chatKey: 'b', jobId: 'b' }
    dobermanMock.current = { a, b }
    const view = renderHook(() => useAgentRuns(), { wrapper })
    expect(view.result.current.runs.map(r => [r.projectPath, r.target])).toEqual([
      ['/proj/a', { kind: 'thread', chatId: 'a' }],
      ['/proj/b', { kind: 'thread', chatId: 'b' }],
    ])
    dobermanMock.current = { a: { ...a, turns: [] }, b }
    view.rerender()
    expect(view.result.current.runs.find(r => r.id === 'a')).toMatchObject({ status: 'finished', target: { kind: 'thread', chatId: 'a' } })
    await waitFor(() => expect(notification.send).toHaveBeenCalledWith(expect.objectContaining({
      id: 'a', target: { kind: 'thread', chatId: 'a' },
    })))
  })

  it("議事録メンテ中のシェパードを情報収集AI（meeting）の稼働として出す（#1999。思考中でなければ出さない）", () => {
    correctMock.current = {
      "/proj/a::1_Communication/Minutes/20260101_alpha.md": {
        minutesRelPath: "1_Communication/Minutes/20260101_alpha.md",
        turns: [],
        thinking: true,
        turnStartedAt: 1000,
        updatedVersion: 0,
      },
      "/proj/a::1_Communication/Minutes/20260102_beta.md": {
        minutesRelPath: "1_Communication/Minutes/20260102_beta.md",
        turns: [],
        thinking: false,
        updatedVersion: 0,
      },
    }
    render(<Observer />, { wrapper })
    expect(observed()).toEqual([
      "/proj/a::1_Communication/Minutes/20260101_alpha.md::meeting::correct|ProjA|meeting|correcting-minutes|running",
    ])
  })

  it("議事録メンテのセッションタイトルが届いていれば detail へ載る（#1963）", () => {
    correctMock.current = {
      "/proj/a::1_Communication/Minutes/20260101_alpha.md": {
        minutesRelPath: "1_Communication/Minutes/20260101_alpha.md",
        turns: [],
        thinking: true,
        title: "議事録メンテ: 20260101_alpha.md",
        turnStartedAt: 1000,
        updatedVersion: 0,
      },
    }
    render(<Observer />, { wrapper })
    expect(observed()[0]).toContain("議事録メンテ: 20260101_alpha.md")
  })

  it("#2820: 議事録修正の安定した会話先を終了行にも残す", () => {
    const id = "/proj/a::1_Communication/Minutes/old.md"
    const chat: MinutesCorrectChat = {
      minutesRelPath: "1_Communication/Minutes/renamed.md", turns: [], thinking: true,
      updatedVersion: 0,
    }
    correctMock.current = { [id]: chat }
    const view = renderHook(() => useAgentRuns(), { wrapper })
    expect(view.result.current.runs[0].target).toEqual({ kind: "minutes-correction", chatKey: "1_Communication/Minutes/old.md" })
    correctMock.current = { [id]: { ...chat, thinking: false } }
    view.rerender()
    expect(view.result.current.runs[0]).toMatchObject({
      status: "finished", target: { kind: "minutes-correction", chatKey: "1_Communication/Minutes/old.md" },
    })
  })

  it("登録側が detail を差し替えると live の行もそのタイトルに変わる（#1963）", () => {
    const view = render(
      <AgentRunsProvider>
        <Publisher runs={[run("/proj/a::work::s1", { detail: "添付の資料をレビューして次回の打合せに…" })]} />
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work|添付の資料をレビューして次回の打合せに…|running"])

    view.rerender(
      <AgentRunsProvider>
        <Publisher runs={[run("/proj/a::work::s1", { detail: "添付資料のレビュー" })]} />
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work|添付資料のレビュー|running"])
  })

  it("publish した run 集合の差し替えが一覧へ反映される", () => {
    const view = render(
      <AgentRunsProvider>
        <Publisher runs={[run("/proj/a::work::s1")]} />
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work||running"])

    view.rerender(
      <AgentRunsProvider>
        <Publisher runs={[run("/proj/a::work::s2", { startedAt: 2000 })]} />
        <Observer />
      </AgentRunsProvider>
    )
    // 稼働中が上、終了（未確認）が下（#1400）。s1 は消えたのではなく終了として残る。
    expect(observed()).toEqual([
      "/proj/a::work::s2|ProjA|work||running",
      "/proj/a::work::s1|ProjA|work||finished",
    ])
  })
})

describe("AgentRunsProvider 終了の保持（#1400）", () => {
  it("notifies once per confirmed finish, but not for a transient retract/re-publish", async () => {
    notification.enabled = true
    const a = run("/proj/a::work::s1")
    const b = run("/proj/a::work::s2")
    const view = render(<AgentRunsProvider><Publisher runs={[a, b]} /><Observer /></AgentRunsProvider>)
    view.rerender(<AgentRunsProvider><Publisher runs={[b]} /><Observer /></AgentRunsProvider>)
    await waitFor(() => expect(notification.send).toHaveBeenCalledTimes(1))
    view.rerender(<AgentRunsProvider><Publisher runs={[]} /><Observer /></AgentRunsProvider>)
    view.rerender(<AgentRunsProvider><Publisher runs={[b]} /><Observer /></AgentRunsProvider>)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(notification.send).toHaveBeenCalledTimes(1)
    view.rerender(<AgentRunsProvider><Publisher runs={[]} /><Observer /></AgentRunsProvider>)
    await waitFor(() => expect(notification.send).toHaveBeenCalledTimes(2))
  })

  it("does not notify when the preference is off", async () => {
    const view = render(<AgentRunsProvider><Publisher runs={[run("/proj/a::work::s1")]} /><Observer /></AgentRunsProvider>)
    view.rerender(<AgentRunsProvider><Publisher runs={[]} /><Observer /></AgentRunsProvider>)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(notification.send).not.toHaveBeenCalled()
    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work||finished"])
  })
  it("同じ id が再び走り出すと終了行は消え、稼働中の 1 行だけになる（AC-9）", () => {
    const view = render(
      <AgentRunsProvider>
        <Publisher runs={[run("/proj/a::work::s1", { detail: "1 ターン目" })]} />
        <Observer />
      </AgentRunsProvider>
    )
    // 1 ターン目が終わる（登録側が publish 集合から落とす）。
    view.rerender(
      <AgentRunsProvider>
        <Publisher runs={[]} />
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work|1 ターン目|finished"])

    // 同じ会話で 2 ターン目を開始する（live 先勝ち）。
    view.rerender(
      <AgentRunsProvider>
        <Publisher runs={[run("/proj/a::work::s1", { detail: "2 ターン目" })]} />
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toEqual(["/proj/a::work::s1|ProjA|work|2 ターン目|running"])
  })

  it("終了行は上限 20 件で、台帳に入るのが古いものから落ちる（AC-10）", () => {
    const many = Array.from({ length: 21 }, (_, i) => run(`/proj/a::work::s${i}`, { detail: `run${i}` }))
    const view = render(
      <AgentRunsProvider>
        <Publisher runs={many} />
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toHaveLength(21)

    view.rerender(
      <AgentRunsProvider>
        <Publisher runs={[]} />
        <Observer />
      </AgentRunsProvider>
    )
    const rows = observed()
    expect(rows).toHaveLength(20)
    // 新しい順に並び、最初に live へ載った s0 が溢れて落ちる。
    expect(rows[0]).toBe("/proj/a::work::s20|ProjA|work|run20|finished")
    expect(rows.at(-1)).toBe("/proj/a::work::s1|ProjA|work|run1|finished")
    expect(rows).not.toContain("/proj/a::work::s0|ProjA|work|run0|finished")
  })

  it("会議は聞き取り → 停止 → 議事録生成 → 完成 を通じて 1 行のまま終了へ移る（AC-5 相当）", async () => {
    notification.enabled = true
    const base = {
      projectName: "ProjA",
      liveStatus: "listening" as const,
      statusLine: null,
      errorMsg: null,
      transcript: [],
      rootQuestion: null,
      stopRequested: false,
      minutes: null,
      processExited: false,
      warnings: [],
      id: "listen-1",
      projectDir: "/proj/a",
      startedAt: 100,
    }
    const rerender = (session: ListenSession) => {
      listenMock.current = { "/proj/a": session }
      view.rerender(
        <AgentRunsProvider>
          <Observer />
        </AgentRunsProvider>
      )
    }
    listenMock.current = { "/proj/a": { ...base, phase: "live" } }
    const view = render(
      <AgentRunsProvider>
        <Observer />
      </AgentRunsProvider>
    )
    expect(observed()).toEqual(["/proj/a::meeting::listen-1|ProjA|meeting|listening|running"])

    // 停止要求中も稼働のまま（終了表示へ先走らない）。
    rerender({ ...base, phase: "live", stopRequested: true })
    expect(observed()).toEqual(["/proj/a::meeting::listen-1|ProjA|meeting|stopping|running"])

    // 議事録生成中も同じ 1 行（旧実装は listen 行の終了 + post 行の 2 行になっていた）。
    rerender({ ...base, phase: "post", stopRequested: true })
    expect(observed()).toEqual(["/proj/a::meeting::listen-1|ProjA|meeting|recording|running"])
    rerender({ ...base, phase: "post", stopRequested: true, postStep: "minutes" })
    expect(observed()).toEqual(["/proj/a::meeting::listen-1|ProjA|meeting|minutes|running"])
    expect(notification.send).not.toHaveBeenCalled()

    // 議事録が出たら終了（未確認）へ。
    rerender({
      ...base, phase: "post", stopRequested: true, minutes: { path: "m.md", text: "..." },
      errorMsg: "保存後の処理でエラー",
      postProgress: { done: 3, total: 3, failed: 1, audio_position_s: 30, audio_total_s: 30, eta_s: 0, seconds_per_audio_second: null },
    })
    expect(observed()).toEqual(["/proj/a::meeting::listen-1|ProjA|meeting|done|finished"])
    // 通知には一覧の行と同じ表示名の材料（プロジェクト名・作業内容）を渡す（#2605）。
    await waitFor(() => expect(notification.send).toHaveBeenCalledOnce())
    const sent = notification.send.mock.calls[0][0]
    expect(sent).toMatchObject({ id: "/proj/a::meeting::listen-1", agent: "meeting", projectName: "ProjA", meeting: { step: "done", outcome: "partial", failedIntervals: 1 }, status: "finished" })
    expect(primaryLabel(sent)).toBe("議事録を保存しました（一部未認識）")
    expect(completionCopy(sent)).toEqual({ title: primaryLabel(sent), body: "ProjA の作業が終了しました" })
  })
})
