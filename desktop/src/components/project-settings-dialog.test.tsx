// @vitest-environment jsdom
// ProjectSettingsDialog（#1343）の回帰テスト。#1434 で足した 2 点を固める:
// - 保存成功後に種別の観測点を取り直させ、消費側（常駐犬タブ）へ新しい種別が届く
// - 種別が未設定のとき、select に見えている既定がそのまま保存される（表示と結果の一致）
// 外部 I/O（lib/project-settings.ts）だけ差し替え、provider は実物を使う。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

const {
  getProjectSettingMock,
  setProjectSettingMock,
  setProjectSettingFromStdinMock,
  listProjectSettingsMock,
  getProjectTypeMock,
  listConnectorsMock,
  diagnosticMock,
  getPluginActionsMock,
} = vi.hoisted(() => ({
  getProjectSettingMock: vi.fn(),
  setProjectSettingMock: vi.fn(),
  setProjectSettingFromStdinMock: vi.fn(),
  listProjectSettingsMock: vi.fn(),
  getProjectTypeMock: vi.fn(),
  listConnectorsMock: vi.fn(),
  diagnosticMock: vi.fn(),
  getPluginActionsMock: vi.fn(),
}))

vi.mock("@/lib/project-settings", () => ({
  getProjectSetting: getProjectSettingMock,
  setProjectSetting: setProjectSettingMock,
  setProjectSettingFromStdin: setProjectSettingFromStdinMock,
  listProjectSettings: listProjectSettingsMock,
  getProjectType: getProjectTypeMock,
}))

vi.mock("@/lib/connectors", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/connectors")>()),
  listConnectors: listConnectorsMock,
}))

vi.mock("@/lib/plugins", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/plugins")>()),
  getPluginActions: getPluginActionsMock,
}))

vi.mock("@/lib/app-log", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/app-log")>()),
  recordAppDiagnostic: diagnosticMock,
}))

import { ProjectSettingsDialog } from "./project-settings-dialog"
import { ProjectTypeProvider } from "@/hooks/project-type-provider"
import { useProjectType } from "@/hooks/use-project-type"

const DIR = "/org/proj"

// 消費側（中央 AI ペインの常駐犬タブ相当）と歯車ダイアログを同じ provider の下に並べる。
function Harness() {
  const type = useProjectType(DIR)
  return (
    <>
      <span data-testid="observed-type">{type ?? "(unset)"}</span>
      <ProjectSettingsDialog open onOpenChange={() => {}} projectDir={DIR} />
    </>
  )
}

/** project.type だけ与え、テキスト系 key は未設定にする。 */
function stubSettings(projectType: string | null) {
  getProjectSettingMock.mockImplementation((_root: string, _dir: string, key: string) =>
    Promise.resolve(key === "project.type" ? projectType : null)
  )
  setProjectSettingMock.mockResolvedValue(undefined)
  listConnectorsMock.mockResolvedValue([])
  listProjectSettingsMock.mockResolvedValue({ settings: {}, legacySources: {}, installHints: [] })
  getPluginActionsMock.mockResolvedValue([])
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe("ProjectSettingsDialog", () => {
  it("保存すると種別を取り直し、消費側へ新しい種別が届く（#1434 AC-1/AC-2）", async () => {
    stubSettings("software_dev")
    getProjectTypeMock.mockResolvedValueOnce("software_dev").mockResolvedValueOnce("strategy")

    render(
      <ProjectTypeProvider>
        <Harness />
      </ProjectTypeProvider>
    )

    // 変更前: 消費側は software_dev を観測している（= パグが常駐する状態）。
    await waitFor(() => expect(screen.getByTestId("observed-type").textContent).toBe("software_dev"))
    // フォームのハイドレート完了を待ってから保存する。
    await screen.findByText("プロジェクト種別")

    fireEvent.click(screen.getByText("保存"))

    // 保存成功で観測点が取り直され、再起動なしに新しい種別へ切り替わる。
    await waitFor(() => expect(screen.getByTestId("observed-type").textContent).toBe("strategy"))
    expect(getProjectTypeMock).toHaveBeenCalledTimes(2)
  })

  it("種別が未設定なら、select に見えている既定（コンサルティング）を保存する（#1434 AC-7）", async () => {
    stubSettings(null)
    getProjectTypeMock.mockResolvedValue(null)

    render(
      <ProjectTypeProvider>
        <Harness />
      </ProjectTypeProvider>
    )

    await screen.findByText("プロジェクト種別")
    expect(screen.getByLabelText("プロジェクト種別").textContent).toBe("コンサルティング")

    fireEvent.click(screen.getByText("保存"))

    await waitFor(() =>
      expect(setProjectSettingMock).toHaveBeenCalledWith(expect.any(String), DIR, "project.type", "strategy")
    )
  })

  it("種別が設定済みで何も触らなければ書き込まない（既存挙動: 変わった key だけ書く）", async () => {
    stubSettings("software_dev")
    getProjectTypeMock.mockResolvedValue("software_dev")

    render(
      <ProjectTypeProvider>
        <Harness />
      </ProjectTypeProvider>
    )

    await screen.findByText("プロジェクト種別")
    fireEvent.click(screen.getByText("保存"))

    await waitFor(() => expect(getProjectTypeMock).toHaveBeenCalledTimes(2))
    expect(setProjectSettingMock).not.toHaveBeenCalled()
  })

  it("未設定の録音自動削除はオンで表示し、外した案件に false を保存する", async () => {
    stubSettings("strategy")
    getProjectTypeMock.mockResolvedValue("strategy")
    render(<ProjectTypeProvider><Harness /></ProjectTypeProvider>)
    const box = await screen.findByRole("checkbox", { name: "会議から30日以上経った議事録の素材を自動削除する" })
    expect(box.getAttribute("aria-checked")).toBe("true")
    // 補足で対象範囲（途中経過も含む）と削除の影響が読める（Issue #567 AC-5）
    const note = document.getElementById(box.getAttribute("aria-describedby") ?? "")
    expect(note?.textContent).toMatch(/録音・文字起こし本文・途中経過が共有先からも消え、素材から議事録を作り直せなくなります。議事録は残ります。/)
    fireEvent.click(box)
    fireEvent.click(screen.getByText("保存"))
    await waitFor(() => expect(setProjectSettingMock).toHaveBeenCalledWith(expect.anything(), DIR, "doberman.auto_delete_recordings", "false"))
  })

  it("自動整備は未設定なら有効で表示し、外して保存すると doberman.auto_patrol に false を書く（#3489 AC-10）", async () => {
    stubSettings("strategy")
    getProjectTypeMock.mockResolvedValue("strategy")
    render(<ProjectTypeProvider><Harness /></ProjectTypeProvider>)
    const box = await screen.findByRole("checkbox", { name: "プロジェクトを開いたときに自動で整備する" })
    expect(box.getAttribute("aria-checked")).toBe("true")
    fireEvent.click(box)
    fireEvent.click(screen.getByText("保存"))
    await waitFor(() => expect(setProjectSettingMock).toHaveBeenCalledWith(expect.anything(), DIR, "doberman.auto_patrol", "false"))
    expect(setProjectSettingMock).toHaveBeenCalledTimes(1)
  })

  it("止めてある案件は外れた状態で表示し、戻して保存すると true を書く（#3489）", async () => {
    stubSettings("strategy")
    getProjectSettingMock.mockImplementation((_root: string, _dir: string, key: string) =>
      Promise.resolve(key === "project.type" ? "strategy" : key === "doberman.auto_patrol" ? "false" : null)
    )
    getProjectTypeMock.mockResolvedValue("strategy")
    render(<ProjectTypeProvider><Harness /></ProjectTypeProvider>)
    const box = await screen.findByRole("checkbox", { name: "プロジェクトを開いたときに自動で整備する" })
    expect(box.getAttribute("aria-checked")).toBe("false")
    fireEvent.click(box)
    fireEvent.click(screen.getByText("保存"))
    await waitFor(() => expect(setProjectSettingMock).toHaveBeenCalledWith(expect.anything(), DIR, "doberman.auto_patrol", "true"))
  })
})

// 通知先の節（#2611）。connector の宣言だけから欄を作り、宣言した層へ書く。
const CHAT = {
  name: "chat",
  installed: true,
  detailCode: null,
  settings: [
    { key: "project.connectors.chat.alerts", name: "alerts", type: "boolean", layer: "project", required: false, secret: false, description: "" },
    { key: "project.connectors.chat.channel", name: "channel", type: "string", layer: "project", required: true, secret: false, description: "投稿先" },
    { key: "connectors.chat.token", name: "token", type: "string", layer: "org", required: true, secret: true, description: "" },
  ],
}

function renderNotify(orgId: string | undefined, listing: Partial<{ settings: Record<string, string | null>; legacySources: Record<string, string>; installHints: string[] }> = {}, connectors: unknown[] = [CHAT]) {
  stubSettings("strategy")
  getProjectTypeMock.mockResolvedValue("strategy")
  listConnectorsMock.mockResolvedValue(connectors)
  listProjectSettingsMock.mockResolvedValue({ settings: {}, legacySources: {}, installHints: [], ...listing })
  setProjectSettingFromStdinMock.mockResolvedValue(undefined)
  render(
    <ProjectTypeProvider>
      <ProjectSettingsDialog open onOpenChange={() => {}} projectDir={DIR} orgId={orgId} />
    </ProjectTypeProvider>
  )
}

describe("ProjectSettingsDialog 通知先", () => {
  it("connector が無ければ導入の案内だけを出し、旧設定があれば本体の導入コマンドも出す（AC-2）", async () => {
    renderNotify("acme", { installHints: ["doggies connector add example.com/x@v1"] }, [])
    expect(await screen.findByTestId("notify-empty")).toBeTruthy()
    expect(screen.getByTestId("notify-install-hint").textContent).toContain("doggies connector add example.com/x@v1")
    expect(screen.queryByRole("textbox", { name: /channel/ })).toBeNull()
  })

  it("変わった key だけを宣言の key で書き、secret は標準入力で渡す（AC-3・AC-4・AC-10）", async () => {
    renderNotify("acme", { settings: { "project.connectors.chat.channel": "C1", "connectors.chat.token": "***1234" } })
    const channel = (await screen.findByLabelText("channel *")) as HTMLInputElement
    expect(channel.value).toBe("C1")
    const token = screen.getByLabelText("token *") as HTMLInputElement
    expect(token.value).toBe("")
    expect(token.placeholder).toContain("***1234")

    fireEvent.change(channel, { target: { value: "C2" } })
    fireEvent.change(token, { target: { value: "xoxb-new" } })
    fireEvent.click(screen.getByText("保存"))

    await waitFor(() => expect(setProjectSettingFromStdinMock).toHaveBeenCalledTimes(1))
    expect(setProjectSettingFromStdinMock).toHaveBeenCalledWith(expect.any(String), DIR, "connectors.chat.token", "xoxb-new")
    expect(setProjectSettingMock).toHaveBeenCalledWith(expect.any(String), DIR, "project.connectors.chat.channel", "C2")
    // secret は argv 側の set に一度も渡らない。触っていない boolean も書かない。
    for (const call of setProjectSettingMock.mock.calls) expect(call).not.toContain("xoxb-new")
    expect(setProjectSettingMock).not.toHaveBeenCalledWith(expect.any(String), DIR, "project.connectors.chat.alerts", expect.anything())
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "connector_settings", settings_action: "saved", changed_count: 2, failed_count: 0 })
  })

  it("secret を空のまま保存しても書かない（AC-4）", async () => {
    renderNotify("acme", { settings: { "connectors.chat.token": "***1234" } })
    await screen.findByLabelText("token *")
    fireEvent.click(screen.getByText("保存"))
    await waitFor(() => expect(getProjectTypeMock).toHaveBeenCalled())
    expect(setProjectSettingFromStdinMock).not.toHaveBeenCalled()
  })

  it("org 未指定でも org 層の項目を入力・保存でき、層を付けずに CLI へ渡す（#3149 AC-6）", async () => {
    renderNotify(undefined)
    const token = (await screen.findByLabelText("token *")) as HTMLInputElement
    expect(token.disabled).toBe(false)
    expect(screen.getByText("既定の所属に保存します。org を指定していない他のプロジェクトにも効きます。")).toBeTruthy()
    fireEvent.change(token, { target: { value: "xoxb-default" } })
    fireEvent.click(screen.getByText("保存"))
    await waitFor(() => expect(setProjectSettingFromStdinMock).toHaveBeenCalledWith(expect.any(String), DIR, "connectors.chat.token", "xoxb-default"))
    // 層（--layer）は渡さない。保存先は CLI が既定の所属に決める（#3147）。
    expect(setProjectSettingFromStdinMock.mock.calls[0]).toHaveLength(4)
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "connector_settings", settings_action: "saved", changed_count: 1, failed_count: 0 })
  })

  it("既定の所属に表示名があれば説明に添え、org を指定した案件は従来の説明のまま（#3149 AC-1・AC-3）", async () => {
    stubSettings("strategy")
    getProjectTypeMock.mockResolvedValue("strategy")
    listConnectorsMock.mockResolvedValue([CHAT])
    listProjectSettingsMock.mockResolvedValue({ settings: {}, legacySources: {}, installHints: [] })
    const { unmount } = render(
      <ProjectTypeProvider>
        <ProjectSettingsDialog open onOpenChange={() => {}} projectDir={DIR} orgName="サンプル株式会社" />
      </ProjectTypeProvider>
    )
    expect(await screen.findByText("既定の所属（サンプル株式会社）に保存します。org を指定していない他のプロジェクトにも効きます。")).toBeTruthy()
    unmount()
    renderNotify("acme")
    expect(await screen.findByText("組織（org）に保存します。同じ組織の他のプロジェクトにも効きます。")).toBeTruthy()
    expect(((await screen.findByLabelText("token *")) as HTMLInputElement).disabled).toBe(false)
  })

  it("旧キーから読んだ値には由来を添える（AC-6）", async () => {
    renderNotify("acme", {
      settings: { "project.connectors.chat.channel": "C-OLD" },
      legacySources: { "project.connectors.chat.channel": "legacy:project.slack.channel.id@project" },
    })
    expect(((await screen.findByLabelText("channel *")) as HTMLInputElement).value).toBe("C-OLD")
    expect(screen.getByText(/legacy:project\.slack\.channel\.id@project/)).toBeTruthy()
  })

  it("途中で保存に失敗したら、落ちた key を示して開いたままにする", async () => {
    renderNotify("acme")
    fireEvent.change(await screen.findByLabelText("channel *"), { target: { value: "C3" } })
    setProjectSettingMock.mockRejectedValueOnce(new Error("schema が新しい"))
    fireEvent.click(screen.getByText("保存"))
    expect(await screen.findByText(/project\.connectors\.chat\.channel: schema が新しい/)).toBeTruthy()
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "connector_settings", settings_action: "save_failed", changed_count: 1, failed_count: 1 })
  })

  it("一覧を読めなくても種別は編集でき、理由を出す", async () => {
    stubSettings("strategy")
    listConnectorsMock.mockRejectedValue(new Error("spawn failed"))
    render(
      <ProjectTypeProvider>
        <ProjectSettingsDialog open onOpenChange={() => {}} projectDir={DIR} orgId="acme" />
      </ProjectTypeProvider>
    )
    expect(await screen.findByText(/通知先の設定を読み込めませんでした: spawn failed/)).toBeTruthy()
    expect(screen.getByText("プロジェクト種別")).toBeTruthy()
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "connector_settings", settings_action: "load_failed" })
  })
})

describe("plugin の入口（#2716）", () => {
  it("actions を宣言した plugin が無ければ節を出さない（AC-6）", async () => {
    stubSettings("strategy")
    render(<ProjectTypeProvider><Harness /></ProjectTypeProvider>)
    await screen.findByText("プロジェクト種別")
    expect(screen.queryByTestId("plugin-actions")).toBeNull()
  })

  it("宣言があれば節を出す（title は plugin の文字列のまま）", async () => {
    stubSettings("strategy")
    getPluginActionsMock.mockResolvedValue([
      { plugin: "fx", title: "開発 repo", hint: "", run: "r", input: { label: "X", placeholder: "" }, grant: null },
    ])
    render(<ProjectTypeProvider><Harness /></ProjectTypeProvider>)
    expect(await screen.findByTestId("plugin-actions")).toBeTruthy()
    expect(screen.getByText("開発 repo")).toBeTruthy()
  })
})

