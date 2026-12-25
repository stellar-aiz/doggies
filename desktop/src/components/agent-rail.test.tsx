import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// 左ペインの作業一覧（#1395 → #1926）。主表示（detail、無ければ `{犬の名前}_{プロジェクト名}`）・
// 補助行・点滅・空状態・行クリックの通知を検証する。稼働の供給元（導出 / 登録）は provider の
// 責務なので、ここでは useAgentRuns をモックして表示に集中する。
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { ReactNode } from "react"
import { AgentRail, secondaryLabel } from "./agent-rail"
import { primaryLabel } from "./agent-run-label"
import { TREE_GUIDE_CLASS } from "./tree-guide"
import { SidebarProvider as PaneTestSidebarProvider } from "@/components/ui/sidebar"
import { applyLanguage } from "@/lib/i18n"
import type { AgentRun } from "@/hooks/useAgentRuns"

vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: vi.fn().mockResolvedValue(undefined) }))

const runsMock = { current: [] as AgentRun[] }
const dismissMock = vi.fn()
vi.mock("@/hooks/useAgentRuns", () => ({
  useAgentRuns: () => ({ runs: runsMock.current, publish: vi.fn(), retract: vi.fn(), dismiss: dismissMock }),
}))

// SidebarProvider は useIsMobile 経由で matchMedia を触る（jsdom は未実装）。
beforeAll(() => {
  window.matchMedia = vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })
})

afterEach(() => {
  cleanup()
  applyLanguage("ja")
  vi.clearAllMocks()
})

const wrap = (node: ReactNode) => render(<SidebarProvider>{node}</SidebarProvider>)

// 期待値の "HH:MM" は実装と同じローカル時刻から作る（タイムゾーン非依存にするため）。
const hhmm = (at: number) => new Date(at).toTimeString().slice(0, 5)
const STARTED_AT = 1_700_000_000_000
const FINISHED_AT = 1_700_000_600_000

const run = (overrides: Partial<AgentRun> = {}): AgentRun => ({
  id: "/proj/a::work::s1",
  projectPath: "/proj/a",
  projectName: "ProjA",
  agent: "work",
  startedAt: 0,
  status: "running",
  ...overrides,
})

/** 終了（未確認）の run（#1400）。 */
const finishedRun = (overrides: Partial<AgentRun> = {}): AgentRun =>
  run({ status: "finished", finishedAt: FINISHED_AT, ...overrides })

describe("AgentRail（#1395）", () => {
  it("議事録の終了行では生成中と表示しない", () => {
    expect(primaryLabel(finishedRun({ meeting: { step: "minutes", failedIntervals: 0 } }))).toBe("議事録の生成")
  })

  it("失敗行の選択と確認済み操作を分ける", async () => {
    const failed = finishedRun({ agent: "meeting", status: "failed", meeting: { step: "minutes", failedIntervals: 0 } })
    runsMock.current = [failed]
    const select = vi.fn()
    wrap(<AgentRail onSelect={select} />)
    await userEvent.click(screen.getByRole("button", { name: /議事録の生成.*失敗しました/ }))
    expect(select).toHaveBeenCalledWith(failed)
    expect(dismissMock).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole("button", { name: /確認済みにして一覧から消す/ }))
    expect(dismissMock).toHaveBeenCalledWith(failed.id)
    expect(select).toHaveBeenCalledTimes(1)
  })

  it("稼働 0 件なら空状態を出す", () => {
    runsMock.current = []
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByText("作業")).toBeTruthy()
    expect(screen.getByText("稼働中のエージェントはありません")).toBeTruthy()
  })

  it("detail 無しは `{犬の名前}_{プロジェクト名}`、detail 有りは作業内容を点滅つきで一覧する", () => {
    runsMock.current = [run(), run({ id: "/proj/b::meeting::listen", projectName: "ProjB", agent: "meeting", detail: "聞き取り中" })]
    const { container } = wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByText("ハスキー_ProjA")).toBeTruthy()
    expect(screen.getByText("聞き取り中")).toBeTruthy()
    expect(container.querySelectorAll(".animate-pulse").length).toBe(2)
  })

  it("行をクリックすると該当 run を通知する（遷移先の解決は呼び出し側）", async () => {
    const onSelect = vi.fn()
    runsMock.current = [run()]
    wrap(<AgentRail onSelect={onSelect} />)

    await userEvent.click(screen.getByText("ハスキー_ProjA"))

    expect(onSelect).toHaveBeenCalledWith(runsMock.current[0])
    // 稼働中行のクリックは遷移だけ（一覧から消さない）。
    expect(dismissMock).not.toHaveBeenCalled()
  })
})

describe("AgentRail 作業内容の主表示（#1926）", () => {
  it("detail を持つ稼働中 run は作業内容が主表示、補助行は `{プロジェクト名} · {犬名} · {HH:MM} 開始`", () => {
    runsMock.current = [run({ detail: "競合3社の粗利比較", startedAt: STARTED_AT })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByText("競合3社の粗利比較")).toBeTruthy()
    expect(screen.getByText(`ProjA · ハスキー · ${hhmm(STARTED_AT)} 開始`)).toBeTruthy()
    expect(screen.queryByText("ハスキー_ProjA")).toBeNull()
    // 見出しは件数つき（#1926 でセクション名を「作業」へ変更）。
    expect(screen.getByText("作業 (1)")).toBeTruthy()
  })

  it("detail 無しの稼働中 run は `{犬名}_{プロジェクト名}` に degrade し、補助行は時刻のみ", () => {
    runsMock.current = [run({ startedAt: STARTED_AT })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByText("ハスキー_ProjA")).toBeTruthy()
    // 犬名・プロジェクト名は主表示に含まれるので補助行では繰り返さない。
    expect(screen.getByText(`${hhmm(STARTED_AT)} 開始`)).toBeTruthy()
    expect(screen.queryByText(/ProjA ·/)).toBeNull()
  })

  it("detail 無しかつ開始時刻不明（0）なら補助行そのものを出さない", () => {
    runsMock.current = [run()]
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByText("ハスキー_ProjA")).toBeTruthy()
    expect(screen.queryByText(/開始/)).toBeNull()
  })

  it("終了行の補助行は `{HH:MM}〜{HH:MM}`", () => {
    runsMock.current = [finishedRun({ detail: "議事録を生成中", startedAt: STARTED_AT })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByText(`ProjA · ハスキー · ${hhmm(STARTED_AT)}〜${hhmm(FINISHED_AT)}`)).toBeTruthy()
  })

  it("tooltip には detail 全文・プロジェクト名・犬名・開始/終了時刻が入る（truncate の救済）", () => {
    runsMock.current = [finishedRun({ detail: "競合3社の粗利比較", startedAt: STARTED_AT })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    const row = screen.getByText("競合3社の粗利比較").closest("button")
    expect(row?.getAttribute("title")).toBe(
      `競合3社の粗利比較 / ハスキー_ProjA / ${hhmm(STARTED_AT)}〜${hhmm(FINISHED_AT)}`
    )
  })
})

describe("primaryLabel / secondaryLabel（#1926）", () => {
  it("detail 有り: 主表示 = detail、補助 = プロジェクト名 · 犬名 · 時刻", () => {
    const r = run({ detail: "経営会議の論点整理", startedAt: STARTED_AT })
    expect(primaryLabel(r)).toBe("経営会議の論点整理")
    expect(secondaryLabel(r)).toBe(`ProjA · ハスキー · ${hhmm(STARTED_AT)} 開始`)
  })

  it("detail 有り・時刻不明: 補助は プロジェクト名 · 犬名 だけ", () => {
    const r = run({ detail: "経営会議の論点整理" })
    expect(secondaryLabel(r)).toBe("ProjA · ハスキー")
  })

  it("detail 無し: 主表示は従来ラベルへ degrade、補助は時刻のみ（時刻も無ければ null）", () => {
    expect(primaryLabel(run({ startedAt: STARTED_AT }))).toBe("ハスキー_ProjA")
    expect(secondaryLabel(run({ startedAt: STARTED_AT }))).toBe(`${hhmm(STARTED_AT)} 開始`)
    expect(secondaryLabel(run())).toBeNull()
  })

  it("終了 run の時刻は `{HH:MM}〜{HH:MM}`（開始不明なら `〜{HH:MM}`）", () => {
    expect(secondaryLabel(finishedRun({ startedAt: STARTED_AT }))).toBe(`${hhmm(STARTED_AT)}〜${hhmm(FINISHED_AT)}`)
    expect(secondaryLabel(finishedRun())).toBe(`〜${hhmm(FINISHED_AT)}`)
  })
})

describe("AgentRail 終了行（#1400）", () => {
  it("終了行は点滅せず、消すボタン（×）を持つ（稼働中は点滅する）", () => {
    runsMock.current = [
      run({ id: "/proj/a::work::s1", detail: "分析中" }),
      finishedRun({ id: "/proj/b::work::s2", projectName: "ProjB" }),
    ]
    const { container } = wrap(<AgentRail onSelect={vi.fn()} />)

    // 点滅は稼働中の 1 件だけ。終了は消すボタン（×、#171）だけ。
    expect(container.querySelectorAll(".animate-pulse").length).toBe(1)
    expect(screen.getByRole("button", { name: "ハスキー_ProjB を確認済みにして一覧から消す" }).querySelector("svg.lucide-x")).toBeTruthy()
    // 状態は行の読み上げ名で判別できる（Issue #197: 見える印は行末だけ）。
    expect(screen.getByRole("button", { name: /^ハスキー 稼働中/ }).textContent).toContain("分析中")
    expect(screen.getByRole("button", { name: /^ハスキー 終了/ }).textContent).toContain("ハスキー_ProjB")
    // 成功を断定する語は使わない（登録側は成功 / 失敗を持たない）。
    expect(screen.queryByText("完了")).toBeNull()
  })

  it("稼働中の主表示だけを青にし、終了すると既定の色に戻る（Issue #456）", () => {
    runsMock.current = [run({ detail: "稼働中の作業" }), finishedRun({ id: "/proj/a::work::s2", detail: "終了した作業" })]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByText("稼働中の作業").className).toContain("text-sky-700")
    expect(screen.getByText("終了した作業").className).not.toContain("text-sky-700")
    // 補足行は稼働中でも青にしない。
    for (const secondary of screen.getAllByText(/^ProjA · ハスキー/)) expect(secondary.className).not.toContain("text-sky-700")

    // 再読み込みせずに状態が変わると色も戻る。
    runsMock.current = [finishedRun({ detail: "稼働中の作業" }), finishedRun({ id: "/proj/a::work::s2", detail: "終了した作業" })]
    rerender(<SidebarProvider><AgentRail onSelect={vi.fn()} /></SidebarProvider>)
    expect(screen.getByText("稼働中の作業").className).not.toContain("text-sky-700")
  })

  it("終了行のクリックは遷移だけを通知し、一覧から消さない（#1634）", async () => {
    const onSelect = vi.fn()
    const target = finishedRun()
    runsMock.current = [target]
    wrap(<AgentRail onSelect={onSelect} />)

    await userEvent.click(screen.getByText("ハスキー_ProjA"))

    // 結果を見に行っても行は残る（他のエージェントを見た後に戻ってこられる）。
    expect(onSelect).toHaveBeenCalledWith(target)
    expect(dismissMock).not.toHaveBeenCalled()
  })

  it("消すボタンのクリックは dismiss だけを呼ぶ（遷移しない・遷移できない run でも消える）", async () => {
    const onSelect = vi.fn()
    const target = finishedRun({ projectName: "消えたプロジェクト" })
    runsMock.current = [target]
    wrap(<AgentRail onSelect={onSelect} />)

    await userEvent.click(screen.getByRole("button", { name: /一覧から消す$/ }))

    expect(dismissMock).toHaveBeenCalledWith(target.id)
    expect(onSelect).not.toHaveBeenCalled()
  })

  it("稼働中行には「終了」ボタンが無い（停止と誤解させない）", () => {
    runsMock.current = [run(), finishedRun({ id: "/proj/b::work::s2", projectName: "ProjB" })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    // 「終了」ボタンは終了行の 1 件だけ。
    expect(screen.getAllByRole("button", { name: /一覧から消す$/ }).length).toBe(1)
    expect(screen.getByRole("button", { name: "ハスキー_ProjB を確認済みにして一覧から消す" })).toBeTruthy()
  })

  it("「終了」ボタンの aria-label は主表示（detail）に追従する", () => {
    runsMock.current = [finishedRun({ detail: "競合3社の粗利比較" })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(screen.getByRole("button", { name: "競合3社の粗利比較 を確認済みにして一覧から消す" })).toBeTruthy()
  })
})

describe("稼働事実と表示文言の分離", () => {
  it.each([
    ["listening", "聞き取り中", "Recording"],
    ["stopping", "会議を終了中", "Ending meeting"],
    ["recording", "録音を確定中", "Finalizing recording"],
    ["minutes", "議事録を生成中", "Generating minutes"],
    ["transcription", "文字起こし中", "Transcribing"],
  ] as const)("会議の %s を表示言語に合わせる", (step, ja, en) => {
    runsMock.current = [run({ meeting: { step, failedIntervals: 0 } })]
    wrap(<AgentRail onSelect={vi.fn()} />)
    expect(screen.getByText(ja)).toBeTruthy()
    act(() => applyLanguage("en"))
    expect(screen.getByText(en)).toBeTruthy()
  })

  it("文字起こしの 0% を表示し、結果が届いたら結果を優先する", () => {
    const meeting = { step: "transcription", failedIntervals: 0, transcriptionPercent: 0 } as const
    expect(primaryLabel(run({ meeting }))).toBe("文字起こし中 0%")
    expect(primaryLabel(finishedRun({ meeting: { ...meeting, outcome: "failed" } }))).toBe("議事録化が完了しませんでした")
  })

  it.each([
    ["importing-minutes", "外部の記録を議事録化中", "Generating minutes from external recordings"],
    ["regenerating-minutes", "議事録を再生成中", "Regenerating minutes"],
    ["maintaining-context", "文脈をメンテ中", "Maintaining context"],
    ["correcting-minutes", "議事録を修正中", "Revising minutes"],
    ["preparing-meeting", "次回会議の準備中", "Preparing the next meeting"],
  ] as const)("%s の事実を保持したまま表示だけ切り替える", (activity, ja, en) => {
    const state = run({ activity })
    runsMock.current = [state]
    wrap(<AgentRail onSelect={vi.fn()} />)
    expect(screen.getByText(ja)).toBeTruthy()
    act(() => applyLanguage("en"))
    expect(screen.getByText(en)).toBeTruthy()
    expect(runsMock.current[0]).toBe(state)
    expect(state.activity).toBe(activity)
  })

  it("固定文言と同じ外部タイトルも原文のまま表示する", () => {
    runsMock.current = [run({ detail: "聞き取り中", activity: "preparing-meeting" })]
    wrap(<AgentRail onSelect={vi.fn()} />)
    act(() => applyLanguage("en"))
    expect(screen.getByText("聞き取り中")).toBeTruthy()
    expect(screen.queryByText("Listening")).toBeNull()
  })
})

describe("AgentRail プロジェクト別の開閉と件数（Issue #153）", () => {
  const A = { projectPath: "/proj/a", projectName: "ProjA" }
  const B = { projectPath: "/proj/b", projectName: "ProjB" }
  const B2 = { projectPath: "/other/b", projectName: "ProjB" }
  const header = (name: string) => screen.getByRole("button", { name: new RegExp(`^${name}\\s*実行中`) })
  const sectionOf = (projectPath: string) => document.querySelector(`[data-group-key="${projectPath}"]`) as HTMLElement

  it("交互に始めた作業も所属先の見出しの下に一度だけ並び、片方を閉じても他方は開いたまま", async () => {
    runsMock.current = [
      run({ ...A, id: "/proj/a::work::s1", detail: "A1" }),
      run({ ...B, id: "/proj/b::work::s1", detail: "B1" }),
      run({ ...A, id: "/proj/a::plan::auto-patrol", agent: "plan", detail: "A2" }),
    ]
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(sectionOf("/proj/a").textContent).toContain("A1")
    expect(sectionOf("/proj/a").textContent).toContain("A2")
    expect(sectionOf("/proj/b").textContent).toContain("B1")
    expect(screen.getAllByText("A1").length).toBe(1)

    await userEvent.click(header("ProjA"))
    expect(screen.queryByText("A1")).toBeNull()
    expect(screen.getByText("B1")).toBeTruthy()
    expect(header("ProjA").getAttribute("aria-expanded")).toBe("false")
    expect(header("ProjB").getAttribute("aria-expanded")).toBe("true")

    await userEvent.click(header("ProjA"))
    expect(screen.getByText("A1")).toBeTruthy()
    expect(screen.getByText("A2")).toBeTruthy()
  })

  it("閉じた見出しにも実行中と終了の件数が出て、状態が変わると追従する", async () => {
    runsMock.current = [
      run({ ...A, id: "/proj/a::work::s1", startedAt: STARTED_AT }),
      run({ ...B, id: "/proj/b::work::s1", startedAt: STARTED_AT + 1 }),
      run({ ...A, id: "/proj/a::plan::auto-patrol", agent: "plan", startedAt: STARTED_AT + 2 }),
      finishedRun({ ...A, id: "/proj/a::work::s0", startedAt: STARTED_AT - 1 }),
    ]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)
    await userEvent.click(header("ProjA"))
    await userEvent.click(header("ProjB"))

    expect(sectionOf("/proj/a").textContent).toContain("実行中 2・終了 1")
    expect(sectionOf("/proj/b").textContent).toContain("実行中 1・終了 0")

    runsMock.current = [
      run({ ...B, id: "/proj/b::work::s1", startedAt: STARTED_AT + 1 }),
      run({ ...A, id: "/proj/a::plan::auto-patrol", agent: "plan", startedAt: STARTED_AT + 2 }),
      finishedRun({ ...A, id: "/proj/a::work::s1", startedAt: STARTED_AT }),
      finishedRun({ ...A, id: "/proj/a::work::s0", startedAt: STARTED_AT - 1 }),
    ]
    rerender(<SidebarProvider><AgentRail onSelect={vi.fn()} /></SidebarProvider>)

    expect(header("ProjA").getAttribute("aria-expanded")).toBe("false")
    // 終了行が末尾へ回っても、見出しの並び（A → B）は入れ替わらない。
    expect([...document.querySelectorAll("[data-group-key]")].map((el) => el.getAttribute("data-group-key"))).toEqual(["/proj/a", "/proj/b"])
    expect(sectionOf("/proj/a").textContent).toContain("実行中 1・終了 2")
    expect(sectionOf("/proj/b").textContent).toContain("実行中 1・終了 0")
  })

  it("同名で projectPath が異なる 2 案件は見出しも件数も開閉も別々", async () => {
    runsMock.current = [
      run({ ...B, id: "/proj/b::work::s1", detail: "本家" }),
      finishedRun({ ...B2, id: "/other/b::work::s1", detail: "別フォルダ" }),
    ]
    wrap(<AgentRail onSelect={vi.fn()} />)

    const headers = screen.getAllByRole("button", { name: /^ProjB\s*実行中/ })
    expect(headers.length).toBe(2)
    expect(sectionOf("/proj/b").textContent).toContain("実行中 1・終了 0")
    expect(sectionOf("/other/b").textContent).toContain("実行中 0・終了 1")

    await userEvent.click(headers[0])
    expect(screen.queryByText("本家")).toBeNull()
    expect(screen.getByText("別フォルダ")).toBeTruthy()
  })

  it("件数の文言は英語でも出る", () => {
    runsMock.current = [run({ ...A }), finishedRun({ ...A, id: "/proj/a::work::s0" })]
    wrap(<AgentRail onSelect={vi.fn()} />)
    act(() => applyLanguage("en"))
    expect(screen.getByText("1 running · 1 finished")).toBeTruthy()
  })
})

describe("AgentRail 自動整備の見出し（Issue #369）", () => {
  const A = { projectPath: "/proj/a", projectName: "ProjA" }
  const B = { projectPath: "/proj/b", projectName: "ProjB" }
  const header = (name: string) => screen.getByRole("button", { name: new RegExp(`^${name}\\s*実行中`) })
  const sectionOf = (key: string) => document.querySelector(`[data-group-key="${key}"]`) as HTMLElement
  const autoTidy = (p: typeof A, overrides: Partial<AgentRun> = {}) =>
    run({ ...p, id: `${p.projectPath}::plan::auto-patrol`, agent: "plan", activity: "tidying-all", target: { kind: "home" }, automatic: true, startedAt: STARTED_AT, ...overrides })

  it("AC-1/AC-2: 自動整備は案件をまたいで 1 つの見出しにまとまり、開くと行に案件名が出る。閉じても件数は残り、行から整備画面へ移れる", async () => {
    const onSelect = vi.fn()
    runsMock.current = [run({ ...A, id: "/proj/a::work::s1", detail: "A の依頼" }), autoTidy(A), autoTidy(B)]
    wrap(<AgentRail onSelect={onSelect} />)

    expect(sectionOf("/proj/a").textContent).toContain("A の依頼")
    expect(sectionOf("/proj/a").textContent).not.toContain("自動で整備中")
    expect(sectionOf("/proj/b")).toBeNull()
    await userEvent.click(header("自動整備"))
    const rows = [...sectionOf("auto-tidy").querySelectorAll("li")].slice(1).map((li) => li.textContent)
    expect(rows).toEqual([expect.stringContaining("ProjA"), expect.stringContaining("ProjB")])
    expect(screen.getByText("作業 (3)")).toBeTruthy()

    await userEvent.click(header("自動整備"))
    expect(screen.queryByText("自動で整備中")).toBeNull()
    expect(screen.getByText("A の依頼")).toBeTruthy()
    expect(sectionOf("auto-tidy").textContent).toContain("実行中 2・終了 0")
    expect(screen.getByText("作業 (3)")).toBeTruthy()

    await userEvent.click(header("自動整備"))
    await userEvent.click(screen.getByText(/ProjB · /))
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ projectPath: "/proj/b", target: { kind: "home" } }))
  })

  it("AC-3: 手動の整備は案件の見出しに残り、各行は一度だけ数える", async () => {
    runsMock.current = [autoTidy(A), run({ ...B, id: "/proj/b::plan::auto-patrol", agent: "plan", activity: "tidying-all" })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    expect(sectionOf("auto-tidy").textContent).toContain("実行中 1・終了 0")
    expect(sectionOf("/proj/b").textContent).toContain("実行中 1・終了 0")
    await userEvent.click(header("自動整備"))
    expect(screen.getAllByText("自動で整備中").length).toBe(2)
  })

  it("AC-4: 終了した自動整備は同じ見出しで数え直し、最後の行を消すと見出しも消える", () => {
    runsMock.current = [autoTidy(A), autoTidy(B, { status: "finished", finishedAt: FINISHED_AT })]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)
    expect(sectionOf("auto-tidy").textContent).toContain("実行中 1・終了 1")

    runsMock.current = [autoTidy(A, { status: "finished", finishedAt: FINISHED_AT })]
    rerender(<SidebarProvider><AgentRail onSelect={vi.fn()} /></SidebarProvider>)
    expect(sectionOf("auto-tidy").textContent).toContain("実行中 0・終了 1")

    runsMock.current = []
    rerender(<SidebarProvider><AgentRail onSelect={vi.fn()} /></SidebarProvider>)
    expect(sectionOf("auto-tidy")).toBeNull()
    expect(screen.queryByText("自動整備")).toBeNull()
  })

  it("Issue #500 AC-1/AC-3: 案件は開き、自動整備は見出しと件数だけを出す。閉じたまま終了しても件数だけが変わる", () => {
    const request = run({ ...A, id: "/proj/a::work::s1", detail: "A の依頼" })
    runsMock.current = [request, autoTidy(A), autoTidy(B)]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)

    expect(header("ProjA").getAttribute("aria-expanded")).toBe("true")
    expect(screen.getByText("A の依頼")).toBeTruthy()
    expect(header("自動整備").getAttribute("aria-expanded")).toBe("false")
    expect(screen.queryByText("自動で整備中")).toBeNull()
    expect(sectionOf("auto-tidy").textContent).toContain("実行中 2・終了 0")

    runsMock.current = [request, autoTidy(A), autoTidy(B, { status: "finished", finishedAt: FINISHED_AT })]
    rerender(<SidebarProvider><AgentRail onSelect={vi.fn()} /></SidebarProvider>)
    expect(header("自動整備").getAttribute("aria-expanded")).toBe("false")
    expect(sectionOf("auto-tidy").textContent).toContain("実行中 1・終了 1")
  })

  it("Issue #500 AC-4: 開いた後は、行の追加・終了・いったん 0 件になっても開いたまま", async () => {
    runsMock.current = [autoTidy(A)]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)
    await userEvent.click(header("自動整備"))

    const show = (runs: AgentRun[]) => {
      runsMock.current = runs
      rerender(<SidebarProvider><AgentRail onSelect={vi.fn()} /></SidebarProvider>)
    }
    show([autoTidy(A), autoTidy(B)])
    expect(header("自動整備").getAttribute("aria-expanded")).toBe("true")
    show([autoTidy(B), autoTidy(A, { status: "finished", finishedAt: FINISHED_AT })])
    expect(header("自動整備").getAttribute("aria-expanded")).toBe("true")
    show([])
    show([autoTidy(B)])
    expect(header("自動整備").getAttribute("aria-expanded")).toBe("true")
  })

  it("Issue #500 AC-5: 手動の整備だけなら案件の見出しの下に開いて出る", () => {
    runsMock.current = [run({ ...B, id: "/proj/b::plan::auto-patrol", agent: "plan", activity: "tidying-all" })]
    wrap(<AgentRail onSelect={vi.fn()} />)
    expect(header("ProjB").getAttribute("aria-expanded")).toBe("true")
    expect(screen.getByText("自動で整備中")).toBeTruthy()
    expect(sectionOf("auto-tidy")).toBeNull()
  })
})

describe("AgentRail 自動整備は最後の見出し（Issue #421）", () => {
  const A = { projectPath: "/proj/a", projectName: "ProjA" }
  const B = { projectPath: "/proj/b", projectName: "ProjB" }
  const header = (name: string) => screen.getByRole("button", { name: new RegExp(`^${name}\\s*実行中`) })
  const groupKeys = () => [...document.querySelectorAll("[data-group-key]")].map((el) => el.getAttribute("data-group-key"))
  const autoTidy = (p: typeof A, overrides: Partial<AgentRun> = {}) =>
    run({ ...p, id: `${p.projectPath}::plan::auto-patrol`, agent: "plan", activity: "tidying-all", target: { kind: "home" }, automatic: true, ...overrides })
  const rerenderWith = (rerender: (ui: ReactNode) => void, runs: AgentRun[]) => {
    runsMock.current = runs
    rerender(<SidebarProvider><AgentRail onSelect={vi.fn()} /></SidebarProvider>)
  }

  it("AC-1: 自動整備の後から通常作業を足しても、開いて閉じても自動整備は全案件の下", async () => {
    runsMock.current = [autoTidy(A, { startedAt: STARTED_AT })]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)

    rerenderWith(rerender, [
      autoTidy(A, { startedAt: STARTED_AT }),
      run({ ...A, id: "/proj/a::work::s1", startedAt: STARTED_AT + 1 }),
      run({ ...B, id: "/proj/b::work::s1", startedAt: STARTED_AT + 2 }),
    ])
    expect(groupKeys()).toEqual(["/proj/a", "/proj/b", "auto-tidy"])

    await userEvent.click(header("自動整備"))
    expect(groupKeys()).toEqual(["/proj/a", "/proj/b", "auto-tidy"])
    await userEvent.click(header("自動整備"))
    expect(groupKeys()).toEqual(["/proj/a", "/proj/b", "auto-tidy"])
  })

  it.each([
    ["早い", STARTED_AT - 10],
    ["同時", STARTED_AT],
    ["遅い", STARTED_AT + 10],
  ])("AC-2: 自動整備の開始が通常案件より%s場合も、終了行への更新前後で自動整備が最後", (_, tidyAt) => {
    // A は後から始めた行が先に並ぶが、案件は最早開始（B → A）の順。
    runsMock.current = [
      autoTidy(A, { startedAt: tidyAt }),
      run({ ...A, id: "/proj/a::work::s2", startedAt: STARTED_AT + 5 }),
      run({ ...B, id: "/proj/b::work::s1", startedAt: STARTED_AT }),
      run({ ...A, id: "/proj/a::work::s1", startedAt: STARTED_AT + 1 }),
    ]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)
    expect(groupKeys()).toEqual(["/proj/b", "/proj/a", "auto-tidy"])

    // provider は終了行を末尾へ送る。
    rerenderWith(rerender, [
      run({ ...A, id: "/proj/a::work::s2", startedAt: STARTED_AT + 5 }),
      finishedRun({ ...B, id: "/proj/b::work::s1", startedAt: STARTED_AT }),
      finishedRun({ ...A, id: "/proj/a::work::s1", startedAt: STARTED_AT + 1 }),
      autoTidy(A, { startedAt: tidyAt, status: "finished", finishedAt: FINISHED_AT }),
    ])
    expect(groupKeys()).toEqual(["/proj/b", "/proj/a", "auto-tidy"])
  })

  it("AC-2: 通常案件が同時刻なら初出順で、自動整備はその後", () => {
    runsMock.current = [
      autoTidy(A, { startedAt: STARTED_AT }),
      run({ ...B, id: "/proj/b::work::s1", startedAt: STARTED_AT }),
      run({ ...A, id: "/proj/a::work::s1", startedAt: STARTED_AT }),
    ]
    wrap(<AgentRail onSelect={vi.fn()} />)
    expect(groupKeys()).toEqual(["/proj/b", "/proj/a", "auto-tidy"])
  })

  it("AC-3: 自動整備のみから最後の終了行を消すと見出しが 0。手動整備のみなら案件見出しだけ", () => {
    runsMock.current = [autoTidy(A, { status: "finished", finishedAt: FINISHED_AT })]
    const { rerender } = wrap(<AgentRail onSelect={vi.fn()} />)
    expect(groupKeys()).toEqual(["auto-tidy"])

    rerenderWith(rerender, [])
    expect(groupKeys()).toEqual([])

    rerenderWith(rerender, [run({ ...B, id: "/proj/b::plan::auto-patrol", agent: "plan", activity: "tidying-all" })])
    expect(groupKeys()).toEqual(["/proj/b"])
  })
})

describe("AgentRail 行末の状態の枠（Issue #197）", () => {
  // jsdom はレイアウトを計算しないので、中心位置が揃うことは UAT のスクリーンショットで確かめる。
  // ここでは「行頭に点が無く、行末の同じ枠に点か × のどちらかだけが入る」構造を固定する。
  const rowOf = (text: string) => screen.getByText(text).closest("button")!.parentElement!

  it("稼働中は行末に点滅する点だけを置き、押せるものを置かない", () => {
    runsMock.current = [run({ detail: "稼働中の作業" })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    const item = rowOf("稼働中の作業")
    const [row, slot] = [...item.children]
    expect(item.children.length).toBe(2)
    expect(row.querySelector(".animate-pulse")).toBeNull()
    expect(slot.tagName).toBe("SPAN")
    expect(slot.getAttribute("aria-hidden")).toBe("true")
    expect(slot.querySelector(".animate-pulse")).toBeTruthy()
    expect(screen.queryByRole("button", { name: /一覧から消す$/ })).toBeNull()
  })

  it("終了は同じ枠に × だけを置き、行頭にも行末にも点を出さない", () => {
    runsMock.current = [finishedRun({ detail: "終了した作業" })]
    const { container } = wrap(<AgentRail onSelect={vi.fn()} />)

    const item = rowOf("終了した作業")
    const [row, slot] = [...item.children]
    expect(item.children.length).toBe(2)
    expect(row.querySelector(".rounded-full")).toBeNull()
    expect(slot.tagName).toBe("BUTTON")
    expect(slot.querySelector("svg.lucide-x")).toBeTruthy()
    expect(container.querySelector(".animate-pulse")).toBeNull()
  })

  it("点の枠の大きさ・位置の class はすべて × のボタンにもある（状態が変わっても作業名の幅が動かない）", () => {
    runsMock.current = [run({ id: "r", detail: "稼働中の作業" }), finishedRun({ id: "f", detail: "終了した作業" })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    const slotClasses = (text: string) => rowOf(text).children[1].className.split(" ")
    const dotSlot = slotClasses("稼働中の作業")
    expect(dotSlot).toContain("size-5")
    expect(slotClasses("終了した作業")).toEqual(expect.arrayContaining(dotSlot))
  })
})

describe("AgentRail 配下の行の字下げと文字サイズ（Issue #171）", () => {
  // jsdom はレイアウトを計算しないので、位置関係は UAT のスクリーンショットで確かめる。
  // ここでは「配下のリストだけが字下げされ、行の文字だけが一段小さい」というクラスの割り当てを固定する。
  it("展開時のリストだけに縦線を引いて字下げし、見出しには引かない（Issue #456）", () => {
    runsMock.current = [run({ detail: "長い日本語の作業名" })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    const [headerList, runList] = document.querySelectorAll("[data-group-key] > ul")
    expect(headerList.className).not.toContain("border-l")
    // 右ペインのツリーと同じ線（tree-guide.ts の定義を共有する）。
    expect(runList.className.split(" ")).toEqual(expect.arrayContaining(TREE_GUIDE_CLASS.split(" ")))
    expect(runList.textContent).toContain("長い日本語の作業名")
  })

  it("消すボタンは文言を持たない × で、行のボタンの横に並ぶ（言語によらず作業名の幅を奪わない）", () => {
    runsMock.current = [finishedRun({ detail: "主表示" })]
    wrap(<AgentRail onSelect={vi.fn()} />)
    act(() => applyLanguage("en"))

    const dismiss = screen.getByRole("button", { name: "Mark 主表示 as reviewed and dismiss" })
    const row = screen.getByText("主表示").closest("button")!
    expect(dismiss.textContent).toBe("")
    expect(dismiss.querySelector("svg.lucide-x")).toBeTruthy()
    expect(dismiss.getAttribute("title")).toBe("Mark as reviewed and dismiss")
    expect(dismiss.parentElement).toBe(row.parentElement)
    expect(row.parentElement!.className).toContain("flex")
    expect(row.className).toContain("flex-1")
    expect(dismiss.className).not.toContain("absolute")
    expect(dismiss.getAttribute("data-sidebar")).toBeNull()
  })

  it("主表示と補足は 11px、案件名と件数は text-xs のまま", () => {
    runsMock.current = [finishedRun({ detail: "主表示", startedAt: STARTED_AT })]
    wrap(<AgentRail onSelect={vi.fn()} />)

    const labels = screen.getByText("主表示").parentElement!
    expect(labels.className).toContain("text-[11px]")
    expect(labels.textContent).toContain(hhmm(FINISHED_AT))
    expect(screen.getByText("実行中 0・終了 1").className).toContain("text-xs")
    const header = screen.getByText("ProjA").closest("button")!
    expect(header.className).toContain("text-xs")
    expect(header.className).not.toContain("text-[11px]")
  })
})

const SidebarProvider = (props: import("react").ComponentProps<typeof PaneTestSidebarProvider>) => <PaneLayoutProvider><PaneTestSidebarProvider {...props} /></PaneLayoutProvider>
