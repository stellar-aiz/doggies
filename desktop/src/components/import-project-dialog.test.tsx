// @vitest-environment jsdom
// ImportProjectDialog の整理（--restructure・#1932）フローの回帰テスト。実機（Tauri）では
// 画面自動操作が使えないため、二段 UI の配線はここが検証の正典
// （docs/history/20260729_desktop-ui-uat-evidence.md）。
// - AC-2: opt-in OFF（既定）では planRestructure を呼ばず、従来どおり importProject で完結する
// - AC-3: プラン確認が items（移動先 / 確信度 / 理由）と unclassified を描画し、
//         チェックを外した項目は applyRestructure の引数に含まれない
// - AC-4: 適用結果で moved と skipped（理由つき）が表示される
// - AC-5: opt-in チェックに LLM 実行（1 回）と費用の告知文言が出る
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { RestructureItem } from "@/lib/projects"

const { chooseDirectoryMock, getProjectTypeMock, importProjectMock, planRestructureMock, applyRestructureMock } =
  vi.hoisted(() => ({
    chooseDirectoryMock: vi.fn(),
    getProjectTypeMock: vi.fn(),
    importProjectMock: vi.fn(),
    planRestructureMock: vi.fn(),
    applyRestructureMock: vi.fn(),
  }))

vi.mock("@/lib/dialog", () => ({ chooseDirectory: chooseDirectoryMock }))
vi.mock("@/lib/project-settings", () => ({ getProjectType: getProjectTypeMock }))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({
    projects: [],
    isLoading: false,
    error: null,
    initialLoaded: true,
    refresh: vi.fn(),
    importProject: importProjectMock,
    planRestructure: planRestructureMock,
    applyRestructure: applyRestructureMock,
    createProject: vi.fn(),
    removeProject: vi.fn(),
    setFavorite: vi.fn(),
    relinkProject: vi.fn(),
  }),
}))

import { ImportProjectDialog } from "./import-project-dialog"

const DIR = "/reg/client_a"

const MINUTES: RestructureItem = {
  source: "20260801_定例.md",
  destination: "1_Communication",
  confidence: 0.9,
  reason: "定例会議の議事録",
}
const REPORT_PDF: RestructureItem = {
  source: "決算書.pdf",
  destination: "2_Data",
  confidence: 0.8,
  reason: "財務データ",
}

const PLAN = {
  items: [MINUTES, REPORT_PDF],
  unclassified: [{ source: "memo.bin", destination: "", confidence: 0.05, reason: "用途不明", cause: "low_confidence" }],
  plan_path: `${DIR}/.doggies/restructure/plan.json`,
}

beforeEach(() => {
  chooseDirectoryMock.mockResolvedValue(DIR)
  getProjectTypeMock.mockResolvedValue(null)
  importProjectMock.mockResolvedValue(undefined)
  planRestructureMock.mockResolvedValue(PLAN)
  applyRestructureMock.mockResolvedValue({ moved: [], skipped: [], unclassified: [] })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

// Radix は開いている間 body に pointer-events:none を敷くため、既定チェックを外す。
const user = () => userEvent.setup({ pointerEventsCheck: 0 })

/** ダイアログを開き、フォルダを選び終えた状態にする。 */
async function openAndPick(onRegistered?: (path: string) => void) {
  const u = user()
  render(
    <ImportProjectDialog onRegistered={onRegistered}>
      <button>インポート起動</button>
    </ImportProjectDialog>
  )
  await u.click(screen.getByRole("button", { name: "インポート起動" }))
  await u.click(screen.getByRole("button", { name: /フォルダを選択/ }))
  await waitFor(() => expect(screen.getByText(DIR)).toBeTruthy())
  return u
}

/** opt-in を ON にしてインポートし、プラン確認まで進める。 */
async function reachPlanStep(onRegistered?: (path: string) => void) {
  const u = await openAndPick(onRegistered)
  await u.click(screen.getByLabelText("既存ファイルの整理を AI に提案させる"))
  await u.click(screen.getByRole("button", { name: "インポート" }))
  await waitFor(() => expect(screen.getByText("既存ファイルの整理案")).toBeTruthy())
  return u
}

describe("整理の opt-in（#1932 AC-2 / AC-5）", () => {
  it("既定 OFF では importProject だけを呼び、planRestructure を呼ばない", async () => {
    const u = await openAndPick()

    await u.click(screen.getByRole("button", { name: "インポート" }))

    await waitFor(() => expect(importProjectMock).toHaveBeenCalledWith(DIR, undefined, "strategy"))
    expect(planRestructureMock).not.toHaveBeenCalled()
    expect(applyRestructureMock).not.toHaveBeenCalled()
  })

  it("チェックに LLM 1 回の実行と費用・所要時間の告知が出る", async () => {
    await openAndPick()

    const note = screen.getByText(/AI が 1 回だけ作成します/)
    expect(note.textContent).toContain("LLM の実行費用がかかり")
    expect(note.textContent).toContain("数分かかることがあります")
    expect(note.textContent).toContain("承認した項目だけを移動")
  })

  it("ON にすると planRestructure を呼び、importProject は呼ばない", async () => {
    await reachPlanStep()

    expect(planRestructureMock).toHaveBeenCalledWith(DIR, undefined, "strategy")
    expect(importProjectMock).not.toHaveBeenCalled()
  })

  it("プラン生成に失敗してもインポート自体は完了している旨を出す", async () => {
    planRestructureMock.mockResolvedValue(null)
    const u = await openAndPick()
    await u.click(screen.getByLabelText("既存ファイルの整理を AI に提案させる"))

    await u.click(screen.getByRole("button", { name: "インポート" }))

    await waitFor(() => expect(screen.getByText(/インポートは完了しましたが/)).toBeTruthy())
  })

  // provider は整理相の失敗を共有の error state に載せず throw する（#1865 の App レベル
  // ゲートでダイアログごと unmount されないため）。受け止めるのはここ。
  it("プラン生成が例外で落ちたら CLI のメッセージを添えてダイアログ内に出す", async () => {
    planRestructureMock.mockRejectedValue(new Error("整理プランを生成できませんでした"))
    const u = await openAndPick()
    await u.click(screen.getByLabelText("既存ファイルの整理を AI に提案させる"))

    await u.click(screen.getByRole("button", { name: "インポート" }))

    await waitFor(() =>
      expect(
        screen.getByText("インポートは完了しましたが、整理案の作成に失敗しました: 整理プランを生成できませんでした")
      ).toBeTruthy()
    )
    // 失敗しても再操作できる（ボタンが busy のまま固まらない）。
    expect(screen.getByRole("button", { name: "インポート" }).hasAttribute("disabled")).toBe(false)
  })
})

describe("プラン確認ステップ（#1932 AC-3）", () => {
  it("items の移動先・確信度・理由と unclassified の理由を描画する", async () => {
    await reachPlanStep()

    expect(screen.getByText(/20260801_定例\.md/).textContent).toContain("→ 1_Communication")
    expect(screen.getByText("定例会議の議事録（確信度 90%）")).toBeTruthy()
    expect(screen.getByText(/決算書\.pdf/).textContent).toContain("→ 2_Data")
    expect(screen.getByText("移動しません（1 件）")).toBeTruthy()
    expect(screen.getByText("AI が移動先を判断できなかったため")).toBeTruthy()
  })

  it("既定は全件チェックで、承認した source をそのまま applyRestructure へ渡す", async () => {
    const u = await reachPlanStep()

    await u.click(screen.getByRole("button", { name: "選択した 2 件を移動" }))

    await waitFor(() =>
      expect(applyRestructureMock).toHaveBeenCalledWith(DIR, [MINUTES.source, REPORT_PDF.source])
    )
  })

  it("チェックを外した項目は applyRestructure の引数に含まれない", async () => {
    const u = await reachPlanStep()

    await u.click(screen.getByLabelText(`${REPORT_PDF.source} を移動する`))
    await u.click(screen.getByRole("button", { name: "選択した 1 件を移動" }))

    await waitFor(() => expect(applyRestructureMock).toHaveBeenCalledWith(DIR, [MINUTES.source]))
  })

  it("全項目のチェックを外すと移動ボタンが無効になる", async () => {
    const u = await reachPlanStep()

    await u.click(screen.getByLabelText(`${MINUTES.source} を移動する`))
    await u.click(screen.getByLabelText(`${REPORT_PDF.source} を移動する`))

    expect(screen.getByRole("button", { name: "選択した 0 件を移動" }).hasAttribute("disabled")).toBe(true)
  })

  it("整理対象が無ければその旨を出す", async () => {
    planRestructureMock.mockResolvedValue({ items: [], unclassified: [], plan_path: PLAN.plan_path })

    await reachPlanStep()

    expect(screen.getByText("整理が必要なファイルは見つかりませんでした。")).toBeTruthy()
  })
})

describe("適用結果ステップ（#1932 AC-4）", () => {
  it("moved と skipped（理由つき）を隠さずに出す", async () => {
    applyRestructureMock.mockResolvedValue({
      moved: [{ ...MINUTES, moved_to: "1_Communication/20260801_定例.md" }],
      skipped: [{ ...REPORT_PDF, cause: "collision" }],
      unclassified: [],
    })
    const u = await reachPlanStep()

    await u.click(screen.getByRole("button", { name: "選択した 2 件を移動" }))

    await waitFor(() => expect(screen.getByText("整理の結果")).toBeTruthy())
    expect(screen.getByText("移動しました（1 件）")).toBeTruthy()
    expect(screen.getByText("→ 1_Communication/20260801_定例.md")).toBeTruthy()
    expect(screen.getByText("移動しませんでした（1 件）")).toBeTruthy()
    expect(screen.getByText("移動先に同名のファイルが既にあるため")).toBeTruthy()
  })

  it("error の skip は CLI の message も添える", async () => {
    applyRestructureMock.mockResolvedValue({
      moved: [],
      skipped: [{ ...MINUTES, cause: "error", message: "Permission denied" }],
      unclassified: [],
    })
    const u = await reachPlanStep()

    await u.click(screen.getByRole("button", { name: "選択した 2 件を移動" }))

    await waitFor(() => expect(screen.getByText("移動に失敗したため: Permission denied")).toBeTruthy())
    expect(screen.getByText("移動したファイルはありません。")).toBeTruthy()
  })

  it("適用に失敗した場合はプラン確認に留まりエラーを出す", async () => {
    applyRestructureMock.mockRejectedValue(new Error("整理プランがありません"))
    const u = await reachPlanStep()

    await u.click(screen.getByRole("button", { name: "選択した 2 件を移動" }))

    await waitFor(() => expect(screen.getByText("整理の適用に失敗しました: 整理プランがありません")).toBeTruthy())
    expect(screen.getByText("既存ファイルの整理案")).toBeTruthy()
    expect(screen.getByRole("button", { name: "選択した 2 件を移動" }).hasAttribute("disabled")).toBe(false)
  })
})

// 登録直後に「登録したプロジェクト」を呼び出し側へ渡す（#1398 AC-3）。呼び出し側（サイドバー）は
// これを選択に使う。渡さなければ従来どおり選択は動かない。
describe("登録の通知（#1398）", () => {
  it("インポート成功で onRegistered に登録したパスを渡す", async () => {
    const onRegistered = vi.fn()
    const u = await openAndPick(onRegistered)

    await u.click(screen.getByRole("button", { name: "インポート" }))

    await waitFor(() => expect(onRegistered).toHaveBeenCalledWith(DIR))
  })

  // #1967: provider は共有 error に載せず throw するので、CLI の文言をダイアログ内に出す。
  it("インポート失敗では CLI の文言を出し、onRegistered を呼ばない", async () => {
    importProjectMock.mockRejectedValue(new Error("パスが存在しません: /reg/client_a"))
    const onRegistered = vi.fn()
    const u = await openAndPick(onRegistered)

    await u.click(screen.getByRole("button", { name: "インポート" }))

    await waitFor(() => expect(screen.getByText(/パスが存在しません/)).toBeTruthy())
    expect(onRegistered).not.toHaveBeenCalled()
  })

  it("整理相へ進む場合も、登録は整理の前に済んでいるので通知する", async () => {
    const onRegistered = vi.fn()
    await reachPlanStep(onRegistered)

    expect(onRegistered).toHaveBeenCalledWith(DIR)
  })
})
