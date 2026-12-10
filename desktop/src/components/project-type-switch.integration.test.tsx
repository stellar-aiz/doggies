import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #1434 の統合テスト。歯車の設定ダイアログ・種別の観測点（ProjectTypeProvider）・中央 AI ペインを
// 同時に実レンダリングし、「種別を変更して保存しても、再マウント無しに常駐犬タブが壊れない」
// ことを検証する（AC-1 / AC-2 / AC-4 の振る舞い。ネイティブシェル上の目視は /uat の担当）。
//
// 差し替えるのは外部 I/O（lib/project-settings の settings 読み書き、chat spawn / FS 読取）と
// 別犬ペインだけ。provider・タブ導出・ダイアログはすべて実物を通す。
import { useState } from "react"
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { i18n } from "@/lib/i18n"

const DIR_A = "/proj/a"
const DIR_B = "/proj/b"

// 選択中プロジェクト（左サイドバーの選択）。AC-4 でプロジェクト往復を再現するため参照で持つ。
const { activeProjectMock } = vi.hoisted(() => ({
  activeProjectMock: { current: { name: "ProjA", path: "/proj/a" } },
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => activeProjectMock.current,
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))

// project.type の永続層（{project}/.doggies/settings.json）を projectDir → 値の store で代用する。
// 「set で書いた値が get / getProjectType に見える」という実 CLI と同じ因果を保つのが要点。
const { typeStore, getProjectSettingMock, setProjectSettingMock, getProjectTypeMock } = vi.hoisted(() => {
  const typeStore = new Map<string, string | null>()
  return {
    typeStore,
    getProjectSettingMock: vi.fn((_root: string, dir: string, key: string) =>
      Promise.resolve(key === "project.type" ? (typeStore.get(dir) ?? null) : null)
    ),
    setProjectSettingMock: vi.fn((_root: string, dir: string, key: string, value: string) => {
      if (key === "project.type") typeStore.set(dir, value)
      return Promise.resolve()
    }),
    getProjectTypeMock: vi.fn((_root: string, dir: string) => Promise.resolve(typeStore.get(dir) ?? null)),
  }
})
vi.mock("@/lib/project-settings", () => ({
  getProjectSetting: getProjectSettingMock,
  setProjectSetting: setProjectSettingMock,
  getProjectType: getProjectTypeMock,
  listProjectSettings: vi.fn().mockResolvedValue({ settings: {}, legacySources: {}, installHints: [] }),
}))
// 通知先の節（#2611）の一覧は本テストの関心外（connector なし）。
vi.mock("@/lib/connectors", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/connectors")>()),
  listConnectors: vi.fn().mockResolvedValue([]),
}))

// ペイン側の外部 I/O は本テストの関心外。
vi.mock("@/lib/chat-journal", () => ({ loadHuskyChats: vi.fn().mockResolvedValue([]) }))
vi.mock("@/lib/project-files", () => ({
  readProjectFile: vi.fn(),
  listMinutes: vi.fn().mockResolvedValue([]),
  writeProjectFile: vi.fn(),
}))
vi.mock("@/components/ai-agent/shepherd-pane", () => ({ ShepherdPane: () => <div /> }))
vi.mock("@/components/ai-agent/doberman-pane", async () => {
  const { TabsTrigger } = await vi.importActual<typeof import("@/components/ui/tabs")>("@/components/ui/tabs")
  return { DobermanPane: () => <div />, DobermanTabBadge: () => null, DobermanTabTrigger: ({ value, className, children }: { value: string; className?: string; children: React.ReactNode }) => <TabsTrigger value={value} className={className}>{children}</TabsTrigger> }
})

import { AiAgentPanel as PaneTestAiAgentPanel } from "@/components/ai-agent-panel"
import { ProjectSettingsDialog } from "@/components/project-settings-dialog"
import { ProjectTypeProvider } from "@/hooks/project-type-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"

// 歯車ダイアログと中央 AI ペインは App では ProjectTypeProvider の共通の下にいる（#1434）。
// 開閉は layout と同じ「open state + 末尾マウント」で、歯車ボタンから開く実フローを再現する。
function Workspace() {
  const [open, setOpen] = useState(false)
  return (
    <ProjectTypeProvider>
      <WorkspaceFocusProvider>
        <button onClick={() => setOpen(true)}>歯車</button>
        <AiAgentPanel />
        <ProjectSettingsDialog open={open} onOpenChange={setOpen} projectDir={activeProjectMock.current.path} />
      </WorkspaceFocusProvider>
    </ProjectTypeProvider>
  )
}

// タブの textContent はアバターの頭文字・犬種ニックネームを含むため、エージェント名だけを拾う。
const AGENT_LABELS = ["情報収集AI", "進捗支援AI", "作業支援AI", "文脈整備AI"]
const tabNames = () =>
  screen.getAllByRole("tab").map((t) => AGENT_LABELS.find((l) => t.textContent?.includes(l)) ?? t.textContent)

/** 歯車を開き、種別を選び直して保存する（保存成功でダイアログは閉じる）。 */
async function changeTypeAndSave(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(screen.getByRole("button", { name: "歯車" }))
  const select = await screen.findByLabelText("プロジェクト種別")
  await user.click(select)
  await user.click(await screen.findByRole("option", { name: label }))
  await user.click(screen.getByRole("button", { name: "保存" }))
  await waitFor(() => expect(screen.queryByLabelText("プロジェクト種別")).toBeNull())
}

beforeAll(() => {
  // jsdom 未実装の DOM API（Radix の Select / スクロール系が触る）。
  Element.prototype.scrollIntoView = vi.fn()
  Element.prototype.hasPointerCapture = vi.fn(() => false)
  Element.prototype.setPointerCapture = vi.fn()
  Element.prototype.releasePointerCapture = vi.fn()
})

beforeEach(() => {
  typeStore.clear()
  activeProjectMock.current = { name: "ProjA", path: DIR_A }
})

afterEach(async () => {
  cleanup()
  await i18n.changeLanguage("ja")
  vi.clearAllMocks()
})

it.each([
  ["ja", ["情報収集AI", "作業支援AI", "文脈整備AI"]],
  ["en", ["Information Gathering AI", "Work Support AI", "Context Maintenance AI"]],
] as const)("selects each agent by its %s role name", async (language, roles) => {
  await i18n.changeLanguage(language)
  const user = userEvent.setup()
  render(<Workspace />)
  for (const role of roles) {
    const tab = await screen.findByRole("tab", { name: new RegExp(role) })
    await user.click(tab)
    expect(tab.getAttribute("aria-selected")).toBe("true")
  }
})

describe("プロジェクト種別の変更と常駐犬タブ（#1434）", () => {
  it("AC-1 / AC-2: 種別を変えても内蔵の常駐犬は同じ 3 匹のまま（種別で出し分ける内蔵の犬は無い）", async () => {
    typeStore.set(DIR_A, "software_dev")
    const user = userEvent.setup()
    render(<Workspace />)
    const builtin = ["情報収集AI", "作業支援AI", "文脈整備AI"]

    await waitFor(() => expect(tabNames()).toEqual(builtin))
    await changeTypeAndSave(user, "コンサルティング")
    await waitFor(() => expect(typeStore.get(DIR_A)).toBe("strategy"))
    expect(tabNames()).toEqual(builtin)

    await changeTypeAndSave(user, "ソフトウェア開発")
    expect(tabNames()).toEqual(builtin)
  })

  it("AC-4: 変更後に別プロジェクトへ切り替えて戻しても、古い種別へ巻き戻らない", async () => {
    typeStore.set(DIR_A, "software_dev")
    typeStore.set(DIR_B, "software_dev")
    const user = userEvent.setup()
    const { rerender } = render(<Workspace />)

    await waitFor(() => expect(tabNames()).toHaveLength(3))
    await changeTypeAndSave(user, "コンサルティング")
    await waitFor(() => expect(typeStore.get(DIR_A)).toBe("strategy"))

    // 左サイドバーで別プロジェクトへ切り替え、戻しても変更後の種別のまま。
    activeProjectMock.current = { name: "ProjB", path: DIR_B }
    rerender(<Workspace />)
    await waitFor(() => expect(tabNames()).toHaveLength(3))
    expect(typeStore.get(DIR_B)).toBe("software_dev")
    activeProjectMock.current = { name: "ProjA", path: DIR_A }
    rerender(<Workspace />)
    await waitFor(() => expect(tabNames()).toHaveLength(3))
    expect(typeStore.get(DIR_A)).toBe("strategy")
  })

  it("AC-5: 保存後にダイアログを読み直しても変更後の種別が表示される", async () => {
    typeStore.set(DIR_A, "software_dev")
    const user = userEvent.setup()
    render(<Workspace />)

    await waitFor(() => expect(tabNames()).toHaveLength(3))
    await changeTypeAndSave(user, "コンサルティング")

    // 閉じたダイアログを開き直すと、settings から読み直した値（コンサルティング）が出る。
    await user.click(screen.getByRole("button", { name: "歯車" }))
    const select = await screen.findByLabelText("プロジェクト種別")
    expect(within(select).getByText("コンサルティング")).toBeTruthy()
  })
})

const AiAgentPanel = () => <PaneLayoutProvider><PaneTestAiAgentPanel /></PaneLayoutProvider>
