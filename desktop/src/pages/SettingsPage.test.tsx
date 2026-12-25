// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { StrictMode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { NotificationReport } from "@/hooks/useCompletionNotifications"
import SettingsPage from "./SettingsPage"
import { applyLanguage } from "@/lib/i18n"

const state = vi.hoisted(() => ({
  appLog: vi.fn(),
  emitTo: vi.fn(),
  getLlmBackend: vi.fn(),
  getTranscriptionInUse: vi.fn(),
  deleteSecret: vi.fn(),
  removeProject: vi.fn(),
  saveSecret: vi.fn(),
  setTheme: vi.fn(),
  setLlmBackend: vi.fn(),
  setCompletionNotifications: vi.fn(),
  checkNotificationStatus: vi.fn(),
  notificationsEnabled: false,
  osReport: null as NotificationReport | null,
}))

vi.mock("@tauri-apps/api/event", () => ({ emitTo: state.emitTo }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: state.appLog }))
vi.mock("@/lib/user-settings", () => ({
  getLlmBackend: state.getLlmBackend,
  setLlmBackend: state.setLlmBackend,
  getTranscriptionInUse: state.getTranscriptionInUse,
}))

vi.mock("@/hooks/useSecrets", () => ({
  useSecrets: () => ({
    exists: {},
    isLoading: false,
    saveSecret: state.saveSecret,
    deleteSecret: state.deleteSecret,
  }),
}))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({
    projects: [{ path: "/a", name: "a" }],
    removeProject: state.removeProject,
    isLoading: false,
    error: null,
  }),
}))
vi.mock("@/hooks/useTheme", () => ({
  useTheme: () => ({ theme: "light", setTheme: state.setTheme, error: null }),
}))
vi.mock("@/hooks/useCompletionNotifications", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/hooks/useCompletionNotifications")>(),
  useCompletionNotifications: () => ({
    enabled: state.notificationsEnabled,
    setEnabled: state.setCompletionNotifications,
    error: null,
    osReport: state.osReport,
    checkStatus: state.checkNotificationStatus,
  }),
}))
vi.mock("@/lib/doggies", () => ({
  getCoreVersion: async () => "1",
  getDesktopVersion: async () => "1",
}))
vi.mock("@/components/create-project-dialog", () => ({ CreateProjectDialog: () => null }))
vi.mock("@/components/import-project-dialog", () => ({ ImportProjectDialog: () => null }))

beforeEach(() => {
  vi.stubEnv("TAURI_ENV_PLATFORM", "darwin")
  vi.resetAllMocks()
  state.appLog.mockResolvedValue(undefined)
  state.emitTo.mockResolvedValue(undefined)
  state.getLlmBackend.mockResolvedValue(null)
  state.getTranscriptionInUse.mockRejectedValue(new Error("not read"))
  state.saveSecret.mockResolvedValue(undefined)
  state.removeProject.mockResolvedValue(undefined)
  state.setTheme.mockResolvedValue(undefined)
  state.setLlmBackend.mockResolvedValue(undefined)
  state.setCompletionNotifications.mockResolvedValue(null)
  state.checkNotificationStatus.mockResolvedValue(undefined)
  state.notificationsEnabled = false
  state.osReport = null
})

function notificationStatus(): string | null {
  const card = screen.getByRole("group", { name: "作業終了の通知" }).closest("[data-slot=card]") as HTMLElement
  return within(card).getByRole("status").textContent
}

function osReport(permission: NotificationReport["permission"]): NotificationReport {
  return { stage: "status", permission, fault: "none" }
}

afterEach(() => { cleanup(); vi.unstubAllEnvs() })

describe("global settings composition", () => {
  it.each(["ja", "en"] as const)("explains a failed Windows query separately from disabled notifications (%s)", (language) => {
    vi.stubEnv("TAURI_ENV_PLATFORM", "windows")
    applyLanguage(language)
    state.osReport = {
      stage: "enable", permission: "unknown", fault: "native_exception",
      error_domain: "WindowsHRESULT", error_code: -2147023728, native_operation: "get_setting",
    }
    try {
      render(<SettingsPage />)
      const group = screen.getByRole("group", { name: language === "ja" ? "作業終了の通知" : "Work completion notifications" })
      const card = group.closest("[data-slot=card]") as HTMLElement
      expect(within(card).getByRole("status").textContent).toContain("doctor")
      expect(card.textContent).not.toContain("Windows の設定 →")
      expect(card.textContent).not.toContain("Windows Settings →")
      const off = within(group).getByRole("button", { name: language === "ja" ? "オフ" : "Off" })
      expect(off.getAttribute("aria-pressed")).toBe("true")
    } finally { applyLanguage("ja") }
  })

  // #2094: 設定は「一般 / 構成」の 2 タブになった。既定は一般のままで、構成タブ
  //（SBOM の読み出し）は開いたときだけ doggies core を叩く。
  it("offers the 構成 tab without mounting it by default", () => {
    render(<SettingsPage />)

    expect(screen.getByRole("tab", { name: "一般" }).getAttribute("aria-selected")).toBe("true")
    expect(screen.getByRole("tab", { name: "構成" }).getAttribute("aria-selected")).toBe("false")
    expect(screen.queryByText("起動中のビルド")).toBeNull()
  })

  // #3172: 文字起こしのモデルは選ばせず、いま使われる手段を表示するだけ（置き場は #3159 のまま一般設定）。
  it("shows the transcription engine in use in general settings without a choice", async () => {
    render(<SettingsPage />)
    await waitFor(() => expect(state.getTranscriptionInUse).toHaveBeenCalled())
    // 読めなかったら出さない。reject が画面に届いてから見る（描画前に見ると、何もしなくても通ってしまう）。
    await act(async () => {
      await state.getTranscriptionInUse.mock.results[0].value.catch(() => {})
    })
    expect(screen.queryByText("文字起こしの手段")).toBeNull()
    cleanup()

    state.getTranscriptionInUse.mockResolvedValue([
      { language: "ja", recognizer: "onnxruntime:haas-ja-v1.5-int8", modelName: "Haas-ja v1.5 INT8" },
      { language: "en", recognizer: "onnxruntime:parakeet-tdt-0.6b-v2-int8", modelName: "Parakeet TDT 0.6B v2 INT8" },
    ])
    render(<SettingsPage />)
    const list = await screen.findByLabelText("文字起こしの手段")
    expect(list.textContent).toContain("日本語の会議Haas-ja v1.5 INT8")
    expect(list.textContent).toContain("英語の会議Parakeet TDT 0.6B v2 INT8")
    const card = list.closest("[data-slot=card]") as HTMLElement
    // モデルを選ばせない。ボタンはパックの入れ直し（#59）の「ファイルから入れる」だけ。
    expect(within(card).queryAllByRole("button").map((b) => b.textContent)).toEqual(["ファイルから入れる"])
    // 「作業終了の通知」の下に置く。
    const notifications = screen.getByRole("group", { name: "作業終了の通知" }).closest("[data-slot=card]") as HTMLElement
    expect(notifications.nextElementSibling).toBe(card)
  })

  it("keeps current sections and offers only light/dark theme choices", () => {
    render(<SettingsPage />)

    expect(screen.getByText("表示設定")).toBeTruthy()
    expect(screen.getByText("プロジェクト")).toBeTruthy()
    expect(screen.getByText("シークレット設定")).toBeTruthy()
    expect(screen.getByText("バージョン情報")).toBeTruthy()
    expect(screen.getByRole("group", { name: "テーマ" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "ライト" }).getAttribute("aria-pressed")).toBe("true")
    expect(screen.getByRole("button", { name: "ダーク" }).getAttribute("aria-pressed")).toBe("false")
    expect(screen.queryByRole("combobox")).toBeNull()
  })

  it("applies theme immediately without marking secret input dirty", () => {
    const dirty = vi.fn()
    render(<SettingsPage onDirtyChange={dirty} />)

    fireEvent.click(screen.getByRole("button", { name: "ダーク" }))
    fireEvent.click(screen.getByTitle("このプロジェクトを管理対象から外す"))

    expect(state.setTheme).toHaveBeenCalledWith("dark")
    expect(state.removeProject).toHaveBeenCalledWith("/a")
    expect(dirty).not.toHaveBeenCalled()
  })

  it("offers a completion notification switch in general settings", () => {
    render(<SettingsPage />)
    const group = screen.getByRole("group", { name: "作業終了の通知" })
    const on = within(group).getByRole("button", { name: "オン" })
    const off = within(group).getByRole("button", { name: "オフ" })
    expect(off.getAttribute("aria-pressed")).toBe("true")
    fireEvent.click(on)
    expect(state.setCompletionNotifications).toHaveBeenCalledExactlyOnceWith(true)
  })

  // #2582: 選択中が見た目で分かり、既定がオフであることを画面が説明する。
  it.each([false, true])("highlights only the selected notification choice (enabled=%s)", (enabled) => {
    state.notificationsEnabled = enabled
    render(<SettingsPage />)
    const group = screen.getByRole("group", { name: "作業終了の通知" })
    const [selected, other] = enabled ? ["オン", "オフ"] : ["オフ", "オン"]
    expect(within(group).getByRole("button", { name: selected }).className).toContain("border-primary")
    expect(within(group).getByRole("button", { name: other }).className).not.toContain("border-primary")
    expect(screen.getByText("既定はオフです。オンにすると OS の通知許可を求めます。")).toBeTruthy()
  })

  it("tells macOS users how to keep notifications until clicked", () => {
    render(<SettingsPage />)
    expect(screen.getByText("macOSで通知を押すまで残したい場合は、システム設定 → 通知 → doggies で通知スタイルを「通知パネル」にしてください。")).toBeTruthy()
  })

  it("explains Windows settings without promising a permission dialog or macOS controls", () => {
    vi.stubEnv("TAURI_ENV_PLATFORM", "windows")
    render(<SettingsPage />)
    expect(screen.getByText("既定はオフです。オンにすると Windows の通知設定を確認します。許可ダイアログは表示されません。")).toBeTruthy()
    expect(screen.getByText("Windows の設定 → システム → 通知で、doggies の通知を許可してください。集中モードなどで通知が抑制される場合もあります。")).toBeTruthy()
    expect(screen.queryByText(/macOSで通知を押すまで/)).toBeNull()
  })

  it("shows the OS permission from the hook even while the switch is off", () => {
    state.osReport = osReport("denied")
    render(<SettingsPage />)
    expect(notificationStatus()).toBe("OSの通知が許可されていません。OSの設定でdoggiesの通知を許可してください。")
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("shows checking until the first OS report arrives", () => {
    render(<SettingsPage />)
    expect(notificationStatus()).toBe("OSの通知: 確認中…")
  })

  it("queries the OS once per settings window even under StrictMode", () => {
    render(<StrictMode><SettingsPage /></StrictMode>)
    expect(state.checkNotificationStatus).toHaveBeenCalledTimes(1)
  })
})

describe("AI provider settings", () => {
  it.each([
    [null, "Claude"],
    ["claude", "Claude"],
    ["codex", "ChatGPT（Codex）"],
  ])("user setting %s を %s として表示する", async (value, selected) => {
    state.getLlmBackend.mockResolvedValue(value)
    render(<SettingsPage />)
    const button = screen.getByRole("button", { name: selected })
    await waitFor(() => expect(button.getAttribute("aria-pressed")).toBe("true"))
    expect(screen.getByRole("group", { name: "AIプロバイダー" })).toBeTruthy()
    expect(screen.getByText(/プロジェクトまたは組織に設定がある場合/)).toBeTruthy()
    expect(screen.getByText(/既存の会話を再開せず/)).toBeTruthy()
  })

  it("保存成功後だけ選択を確定し main へ通知する", async () => {
    let save!: () => void
    state.setLlmBackend.mockReturnValue(new Promise<void>((resolve) => { save = resolve }))
    const pending = vi.fn()
    render(<SettingsPage onPendingChange={pending} />)
    await waitFor(() => expect(screen.queryByText("現在の設定を読み込み中…")).toBeNull())

    const codex = screen.getByRole("button", { name: "ChatGPT（Codex）" })
    fireEvent.click(codex)
    fireEvent.click(codex)
    expect(state.setLlmBackend).toHaveBeenCalledExactlyOnceWith(expect.any(String), "codex")
    expect(codex.getAttribute("aria-pressed")).toBe("false")
    expect(screen.getByText("設定を保存中…")).toBeTruthy()
    save()

    await waitFor(() => expect(codex.getAttribute("aria-pressed")).toBe("true"))
    expect(state.emitTo).toHaveBeenCalledExactlyOnceWith("main", "llm-backend-changed")
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
  })

  it("保存失敗は以前の選択を維持し、再選択でリトライできる", async () => {
    state.setLlmBackend.mockRejectedValueOnce(new Error("save failed")).mockResolvedValueOnce(undefined)
    render(<SettingsPage />)
    await waitFor(() => expect(screen.queryByText("現在の設定を読み込み中…")).toBeNull())
    const codex = screen.getByRole("button", { name: "ChatGPT（Codex）" })

    fireEvent.click(codex)
    expect((await screen.findByRole("alert")).textContent).toContain("save failed")
    expect(codex.getAttribute("aria-pressed")).toBe("false")
    expect(state.emitTo).not.toHaveBeenCalled()
    fireEvent.click(codex)
    await waitFor(() => expect(codex.getAttribute("aria-pressed")).toBe("true"))
    expect(state.setLlmBackend).toHaveBeenCalledTimes(2)
  })

  it("通知失敗は保存済み状態を維持して alert と applog に残す", async () => {
    state.emitTo.mockRejectedValue(new Error("notify failed"))
    render(<SettingsPage />)
    await waitFor(() => expect(screen.queryByText("現在の設定を読み込み中…")).toBeNull())
    const codex = screen.getByRole("button", { name: "ChatGPT（Codex）" })
    fireEvent.click(codex)

    expect((await screen.findByRole("alert")).textContent).toContain("保存しましたが")
    expect(codex.getAttribute("aria-pressed")).toBe("true")
    expect(state.appLog).toHaveBeenCalledWith(expect.stringContaining("notify failed"))
  })
})

describe("secret input dirty ownership", () => {
  it("aggregates fields and clears dirty only when every input is empty", () => {
    const dirty = vi.fn()
    render(<SettingsPage onDirtyChange={dirty} />)
    const first = screen.getByLabelText("Anthropic API Key")
    const second = screen.getByLabelText("Claude 長命トークン")

    fireEvent.change(first, { target: { value: "dummy-one" } })
    fireEvent.change(second, { target: { value: "dummy-two" } })
    expect(dirty).toHaveBeenLastCalledWith(true)

    fireEvent.change(first, { target: { value: "" } })
    expect(dirty).toHaveBeenLastCalledWith(true)
    fireEvent.change(second, { target: { value: "" } })
    expect(dirty).toHaveBeenLastCalledWith(false)
  })

  it("successful save clears only that field from the dirty aggregate", async () => {
    const dirty = vi.fn()
    render(<SettingsPage onDirtyChange={dirty} />)
    const first = screen.getByLabelText("Anthropic API Key") as HTMLInputElement
    const second = screen.getByLabelText("Claude 長命トークン")

    fireEvent.change(first, { target: { value: "dummy-one" } })
    fireEvent.change(second, { target: { value: "dummy-two" } })
    fireEvent.click(screen.getAllByRole("button", { name: "保存" })[0])

    await waitFor(() => expect(first.value).toBe(""))
    expect(dirty).toHaveBeenLastCalledWith(true)
    fireEvent.change(second, { target: { value: "" } })
    expect(dirty).toHaveBeenLastCalledWith(false)
  })

  it("failed save preserves the input and dirty state", async () => {
    state.saveSecret.mockRejectedValue(new Error("save failed"))
    const dirty = vi.fn()
    render(<SettingsPage onDirtyChange={dirty} />)
    const input = screen.getByLabelText("Anthropic API Key") as HTMLInputElement

    fireEvent.change(input, { target: { value: "dummy" } })
    fireEvent.click(screen.getAllByRole("button", { name: "保存" })[0])

    await screen.findByText("save failed")
    expect(input.value).toBe("dummy")
    expect(dirty).toHaveBeenLastCalledWith(true)
    expect(dirty).not.toHaveBeenCalledWith(false)
  })
})

// #2006: 壊れた値を Keychain へ書かせない（保存前に弾き、欄の下にエラーを出す）。
describe("Claude 長命トークンの保存前検査", () => {
  const field = () => screen.getByLabelText("Claude 長命トークン") as HTMLInputElement
  // 「保存」ボタンは複数欄ぶんあるので、入力欄と同じ行に居るものだけを掴む（index 依存にしない）。
  const save = () => within(field().parentElement as HTMLElement).getByRole("button", { name: "保存" })

  it("空白（改行を含む）を除いてから保存する", async () => {
    render(<SettingsPage />)
    const broken = `sk-ant-oat01-${"a".repeat(68)}\n${"b".repeat(28)}`

    fireEvent.change(field(), { target: { value: broken } })
    fireEvent.click(save())

    await waitFor(() =>
      expect(state.saveSecret).toHaveBeenCalledWith("claude_code_oauth_token", broken.replace(/\s/g, ""))
    )
  })

  it("prefix が違う値は保存せずエラーを出す", async () => {
    render(<SettingsPage />)

    fireEvent.change(field(), { target: { value: "sk-ant-api03-not-a-setup-token" } })
    fireEvent.click(save())

    await waitFor(() => expect(screen.getByText(/sk-ant-oat01-/)).toBeTruthy())
    expect(state.saveSecret).not.toHaveBeenCalled()
  })

  it("貼り直すと前回のエラーが消える", async () => {
    render(<SettingsPage />)

    fireEvent.change(field(), { target: { value: "nope" } })
    fireEvent.click(save())
    await waitFor(() => expect(screen.getByText(/sk-ant-oat01-/)).toBeTruthy())

    fireEvent.change(field(), { target: { value: "sk-ant-oat01-ok" } })

    await waitFor(() => expect(screen.queryByText(/長命トークンの形式ではありません/)).toBeNull())
  })
})


describe("OpenAI API key の設定", () => {
  it("API 利用と優先順位を表示し、保存後に入力値を消す", async () => {
    render(<SettingsPage />)
    const field = screen.getByLabelText("OpenAI API Key") as HTMLInputElement
    expect(screen.getByText(/Codex の API 利用/).textContent).toContain("ChatGPT のログインより優先")
    fireEvent.change(field, { target: { value: "  dummy-openai-key  " } })
    fireEvent.click(within(field.parentElement as HTMLElement).getByRole("button", { name: "保存" }))
    await waitFor(() => expect(state.saveSecret).toHaveBeenCalledWith("openai_api_key", "dummy-openai-key"))
    await waitFor(() => expect(field.value).toBe(""))
    expect(state.appLog).not.toHaveBeenCalledWith(expect.stringContaining("dummy-openai-key"))
  })
})
