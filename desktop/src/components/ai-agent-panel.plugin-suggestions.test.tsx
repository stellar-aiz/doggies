import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// husky のおすすめ操作へ plugin の項目を family ごとに足し、共通ランチャーで開始する。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: "/proj/a" }),
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))
vi.mock("@/components/ai-agent/shepherd-pane", () => ({ ShepherdPane: () => <span /> }))
vi.mock("@/components/ai-agent/doberman-pane", async () => {
  const { TabsTrigger } = await vi.importActual<typeof import("@/components/ui/tabs")>("@/components/ui/tabs")
  return { DobermanPane: () => <span />, DobermanTabBadge: () => null, DobermanTabTrigger: ({ value, className, children }: { value: string; className?: string; children: React.ReactNode }) => <TabsTrigger value={value} className={className}>{children}</TabsTrigger> }
})
vi.mock("@/components/ai-agent/agent-avatar-image", () => ({ AgentAvatarImage: () => <span /> }))
vi.mock("@/hooks/use-project-type", () => ({ useProjectType: () => null }))
vi.mock("@/lib/chat-journal", () => ({ loadHuskyChats: () => Promise.resolve([]) }))
vi.mock("@/lib/project-files", () => ({ readProjectFile: vi.fn(), listMinutes: () => Promise.resolve([]), writeProjectFile: vi.fn() }))
vi.mock("@/lib/routine-artifacts", () => ({ findInstructionCandidates: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: () => Promise.resolve() }))
const models = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock("@/lib/models", () => ({
  getModels: models.get,
  subscribeModelsInvalidation: () => () => {},
}))
const chat = vi.hoisted(() => ({ run: vi.fn() }))
vi.mock("@/lib/husky-jobs", () => ({
  listHuskyJobs: async () => [],
  startHuskyChat: async (r: { jobId: string; projectDir: string; view: unknown }) => ({ ...r, generation: 1, revision: 1, connection: "ready", warnings: [] }),
  sendHuskyPrompt: chat.run,
}))

import { AiAgentPanel as PaneTestAiAgentPanel } from "@/components/ai-agent-panel"
import { SUGGESTIONS } from "@/components/ai-agent/agents"
import { PluginSuggestionsContext } from "@/hooks/usePluginSuggestions"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import type { PluginCard, PluginFamily, PluginSuggestionGroup } from "@/lib/plugins"

const ddStart: PluginCard = { title: "DD を始める", hint: "案件の初動", prompt: "/dd:start" }
const ddIssues: PluginCard = { title: "論点を整理する", hint: "", prompt: "/dd:issues" }
const research = (...cards: PluginCard[]): PluginFamily => ({ name: "research", title: "企業調査", cards })
const ops: PluginFamily = { name: "ops", title: "ops", cards: [{ title: "定例を回す", hint: "", prompt: "/dd:ops" }] }
const ddPlugin = (...families: PluginFamily[]): PluginSuggestionGroup => ({ plugin: "dd", families })
const acmePlugin: PluginSuggestionGroup = { plugin: "acme", families: [{ name: "main", title: "main", cards: [{ title: "Acme", hint: "h", prompt: "/acme:go" }] }] }

const mount = (suggestions: PluginSuggestionGroup[]) =>
  render(
    <PluginSuggestionsContext.Provider value={{ suggestions, isLoading: false }}>
      <WorkspaceFocusProvider>
        <AiAgentPanel />
      </WorkspaceFocusProvider>
    </PluginSuggestionsContext.Provider>
  )

const openWork = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
  await screen.findByRole("button", { name: "案件の学びのまとめ" })
  return screen.getByRole("list", { name: "おすすめ操作一覧" })
}

const familyHeaders = () => screen.getAllByRole("button").filter((b) => b.hasAttribute("aria-expanded") && /\(\d+\)$/.test(b.textContent ?? ""))

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn()
})
beforeEach(() => {
  const store = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  })
  models.get.mockResolvedValue([{ dog: "husky", stage: "chat", backend: "claude", model: "opus", source: "frontmatter" }])
  chat.run.mockReturnValue({ promise: new Promise(() => {}), cancel: vi.fn() })
})
afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

describe("husky のおすすめ操作に plugin の項目を足す（#2374、family ごと #3274）", () => {
  it("内蔵の下に plugin 名の見出しと線、その下に family ごとのグループが並ぶ（既定は畳んだ状態）", async () => {
    const user = userEvent.setup()
    mount([ddPlugin(research(ddStart, ddIssues), ops), acmePlugin])
    const list = await openWork(user)
    expect(within(list).getAllByRole("listitem")).toHaveLength(SUGGESTIONS.work.length)
    // plugin 名は開閉しない見出しで、下に幅いっぱいの線（border-b）を引く
    const dd = screen.getByRole("region", { name: "dd のおすすめ操作" })
    const heading = within(dd).getByRole("heading", { name: "dd" })
    expect(heading.className).toContain("border-b")
    expect(heading.closest("button")).toBeNull()
    expect(within(dd).getAllByRole("button", { expanded: false }).map((h) => h.textContent)).toEqual(["企業調査 (2)", "ops (1)"])
    expect(familyHeaders().map((h) => h.textContent)).toEqual(["企業調査 (2)", "ops (1)", "main (1)"])
    expect(familyHeaders()[0].className).toContain("cursor-pointer")
    expect(screen.queryByRole("button", { name: "DD を始める" })).toBeNull()

    await user.click(within(dd).getByRole("button", { name: "企業調査 (2)" }))
    const group = within(dd).getByRole("region", { name: "企業調査" })
    const titles = within(group).getAllByRole("listitem").map((li) => within(li).getByRole("button").getAttribute("aria-label"))
    expect(titles).toEqual(["DD を始める", "論点を整理する"])
    const button = within(group).getByRole("button", { name: "DD を始める" })
    expect(button.textContent).toContain("案件の初動")
    expect(button.querySelector("svg")).toBeTruthy()
    // 説明は 2 行で切り、全文は title 属性で読める
    const hint = within(button).getByText("案件の初動")
    expect(hint.className).toContain("line-clamp-2")
    expect(hint.getAttribute("title")).toBe("案件の初動")
    // 開いていない family は畳んだまま。
    expect(screen.queryByRole("button", { name: "定例を回す" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Acme" })).toBeNull()
  })

  it("family が 1 つだけの plugin でも family の段を省かない（カードが plugin 名の直下に並ばない）", async () => {
    const user = userEvent.setup()
    mount([acmePlugin])
    await openWork(user)
    const acme = screen.getByRole("region", { name: "acme のおすすめ操作" })
    expect(within(acme).getByRole("heading", { name: "acme" })).toBeTruthy()
    expect(within(acme).getByRole("button", { name: "main (1)" }).getAttribute("aria-expanded")).toBe("false")
    expect(screen.queryByRole("button", { name: "Acme" })).toBeNull()
  })

  it("開くと項目が出て、開いた状態は plugin と family の組で再マウントしても残る。畳むと戻る", async () => {
    const user = userEvent.setup()
    const first = mount([ddPlugin(research(ddStart), ops), acmePlugin])
    await openWork(user)
    await user.click(screen.getByRole("button", { name: "企業調査 (1)" }))
    expect(screen.getByRole("button", { name: "企業調査 (1)" }).getAttribute("aria-expanded")).toBe("true")
    expect(localStorage.getItem("doggies.husky.pluginSuggestions.open.dd.research")).toBe("1")
    expect(localStorage.getItem("doggies.husky.pluginSuggestions.open.dd.ops")).toBeNull()
    expect(screen.getByRole("button", { name: "DD を始める" })).toBeTruthy()
    first.unmount()

    mount([ddPlugin(research(ddStart), ops), acmePlugin])
    await openWork(user)
    expect(screen.getByRole("button", { name: "DD を始める" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "定例を回す" })).toBeNull()
    await user.click(screen.getByRole("button", { name: "企業調査 (1)" }))
    expect(screen.queryByRole("button", { name: "DD を始める" })).toBeNull()
    expect(localStorage.getItem("doggies.husky.pluginSuggestions.open.dd.research")).toBeNull()
  })

  it("キーボード（Enter）でも開ける", async () => {
    const user = userEvent.setup()
    mount([ddPlugin(research(ddStart))])
    await openWork(user)
    screen.getByRole("button", { name: "企業調査 (1)" }).focus()
    await user.keyboard("{Enter}")
    expect(screen.getByRole("button", { name: "DD を始める" })).toBeTruthy()
  })

  it("localStorage が使えなくても畳んだまま落ちず、開閉はできる", async () => {
    const boom = () => {
      throw new Error("denied")
    }
    vi.stubGlobal("localStorage", { getItem: boom, setItem: boom, removeItem: boom })
    const user = userEvent.setup()
    mount([ddPlugin(research(ddStart))])
    await openWork(user)
    const header = screen.getByRole("button", { name: "企業調査 (1)" })
    expect(header.getAttribute("aria-expanded")).toBe("false")
    await user.click(header)
    expect(header.getAttribute("aria-expanded")).toBe("true")
  })

  it("押すと共通ランチャーが開き、開始すると prompt が husky に届く", async () => {
    const user = userEvent.setup()
    mount([ddPlugin(research(ddStart))])
    await openWork(user)
    await user.click(screen.getByRole("button", { name: "企業調査 (1)" }))
    await user.click(screen.getByRole("button", { name: "DD を始める" }))
    expect(chat.run).not.toHaveBeenCalled()
    expect(screen.getByText("スキルへの依頼内容を入力してください。")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "開始する" }))
    expect(chat.run).toHaveBeenCalledTimes(1)
    expect(chat.run.mock.calls[0][0]).toMatchObject({ text: "/dd:start", projectDir: "/proj/a" })
  })

  it("宣言された質問と入力例を出し、prompt の後ろへ依頼文を足す", async () => {
    const user = userEvent.setup()
    mount([ddPlugin(research({ ...ddStart, launcher: { question: "何を調べますか？", placeholder: "例: 顧客" } }))])
    await openWork(user)
    await user.click(screen.getByRole("button", { name: "企業調査 (1)" }))
    await user.click(screen.getByRole("button", { name: "DD を始める" }))
    expect(screen.getByText("何を調べますか？")).toBeTruthy()
    await user.type(screen.getByRole("textbox"), "追加の依頼")
    await user.click(screen.getByRole("button", { name: "開始する" }))
    expect(chat.run.mock.calls[0][0].text).toBe("/dd:start 追加の依頼")
  })

  it("plugin が無いときは今と同じ内蔵だけの一覧", async () => {
    const user = userEvent.setup()
    mount([])
    const list = await openWork(user)
    expect(within(list).getAllByRole("listitem")).toHaveLength(SUGGESTIONS.work.length)
    expect(screen.queryByRole("heading", { name: "dd" })).toBeNull()
  })

  it("husky の backend が codex でも plugin の項目を出す（#2768。plugin の skill は Codex にも届く）", async () => {
    models.get.mockResolvedValue([{ dog: "husky", stage: "chat", backend: "codex", model: "gpt-5", source: "frontmatter" }])
    const user = userEvent.setup()
    mount([ddPlugin(research(ddStart))])
    await openWork(user)
    await user.click(screen.getByRole("button", { name: "企業調査 (1)" }))
    expect(screen.getByRole("button", { name: "DD を始める" })).toBeTruthy()
  })
})

const AiAgentPanel = () => <PaneLayoutProvider><PaneTestAiAgentPanel /></PaneLayoutProvider>
