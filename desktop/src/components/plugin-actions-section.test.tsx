// @vitest-environment jsdom
// plugin が宣言した入口（#2716）の節: 確認 → 実行 → bind → 許可の流れと、spawn する argv。
// lib は mock し、この file にも component にも plugin 名・道具名の意味は現れない（fixture の名前は任意）。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

const { invokePluginToolMock, listToolGrantsMock, allowToolMock, revokeToolMock, listBindsMock, approveBindMock } = vi.hoisted(() => ({
  invokePluginToolMock: vi.fn(),
  listToolGrantsMock: vi.fn(),
  allowToolMock: vi.fn(),
  revokeToolMock: vi.fn(),
  listBindsMock: vi.fn(),
  approveBindMock: vi.fn(),
}))

vi.mock("@/lib/tools", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/tools")>()),
  invokePluginTool: invokePluginToolMock,
  listToolGrants: listToolGrantsMock,
  allowTool: allowToolMock,
  revokeTool: revokeToolMock,
}))
vi.mock("@/lib/binds", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/binds")>()),
  listBinds: listBindsMock,
  approveBind: approveBindMock,
}))
vi.mock("@/lib/app-log", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/app-log")>()),
  recordAppDiagnostic: vi.fn(),
}))

import { PluginActionsSection } from "./plugin-actions-section"
import type { PluginAction } from "@/lib/plugins"

const DIR = "/org/proj"
const ACTION: PluginAction = {
  plugin: "fx",
  title: "開発 repo",
  hint: "repo を取り込む",
  run: "intake",
  input: { label: "GitHub の repo", placeholder: "github.com/org/repo" },
  grant: ["read-a", "write-b"],
}

function noBinds() {
  listBindsMock.mockResolvedValue({ projectDir: DIR, opened: [], pending: [], pendingResolved: [], refused: [], warnings: [] })
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe("PluginActionsSection", () => {
  it("宣言の title / label / placeholder をそのまま出し、入力が空のうちは実行できない（AC-4）", async () => {
    listToolGrantsMock.mockResolvedValue({})
    render(<PluginActionsSection projectDir={DIR} actions={[ACTION]} disabled={false} />)
    expect(screen.getByText("開発 repo")).toBeTruthy()
    expect(screen.getByText("repo を取り込む")).toBeTruthy()
    const input = screen.getByLabelText("GitHub の repo") as HTMLInputElement
    expect(input.placeholder).toBe("github.com/org/repo")
    expect((screen.getByRole("button", { name: "確認して実行" }) as HTMLButtonElement).disabled).toBe(true)
    await waitFor(() => expect(listToolGrantsMock).toHaveBeenCalledWith(expect.anything(), DIR))
  })

  it("確認ダイアログに argv をそのまま見せ、承認後に道具を動かし、許可ダイアログで選んだ道具だけ allow する（AC-4・5）", async () => {
    listToolGrantsMock.mockResolvedValue({})
    invokePluginToolMock.mockResolvedValue({ ok: true, message: "用意しました", outputs: {} })
    allowToolMock.mockResolvedValue(undefined)
    noBinds()
    render(<PluginActionsSection projectDir={DIR} actions={[ACTION]} disabled={false} />)
    fireEvent.change(screen.getByLabelText("GitHub の repo"), { target: { value: " github.com/o/r " } })
    fireEvent.click(screen.getByRole("button", { name: "確認して実行" }))
    expect(screen.getByTestId("plugin-action-argv").textContent).toBe("doggies tool fx:intake --yes github.com/o/r")
    fireEvent.click(screen.getByRole("button", { name: "実行する" }))
    await waitFor(() => expect(invokePluginToolMock).toHaveBeenCalledWith(expect.anything(), DIR, "fx:intake", ["github.com/o/r"]))
    // bind の未承認は無いので許可ダイアログへ。道具は宣言順に、既定で全部チェック。
    const list = await screen.findByTestId("plugin-action-grant-tools")
    expect(list.textContent).toContain("fx:read-a")
    expect(list.textContent).toContain("fx:write-b")
    fireEvent.click(screen.getByLabelText("fx:write-b"))
    fireEvent.click(screen.getByRole("button", { name: "許可する" }))
    await waitFor(() => expect(allowToolMock).toHaveBeenCalledTimes(1))
    expect(allowToolMock).toHaveBeenCalledWith(expect.anything(), DIR, "fx:read-a", ["github.com/o/r"])
    // 許可の後に一覧を取り直す。
    await waitFor(() => expect(listToolGrantsMock).toHaveBeenCalledTimes(2))
    expect(screen.getByText("完了しました: 用意しました")).toBeTruthy()
  })

  it("bind の未承認があれば既存の承認ダイアログを挟み、閉じたら許可の提案へ進む", async () => {
    listToolGrantsMock.mockResolvedValue({})
    invokePluginToolMock.mockResolvedValue({ ok: true, message: "ok", outputs: {} })
    approveBindMock.mockResolvedValue(undefined)
    listBindsMock.mockResolvedValue({
      projectDir: DIR, opened: [], pending: ["~/.doggies/repos/x/o/r"], pendingResolved: ["/h/.doggies/repos/x/o/r"], refused: [], warnings: [],
    })
    render(<PluginActionsSection projectDir={DIR} actions={[ACTION]} disabled={false} />)
    fireEvent.change(screen.getByLabelText("GitHub の repo"), { target: { value: "github.com/o/r" } })
    fireEvent.click(screen.getByRole("button", { name: "確認して実行" }))
    fireEvent.click(screen.getByRole("button", { name: "実行する" }))
    expect((await screen.findByTestId("bind-path")).textContent).toBe("~/.doggies/repos/x/o/r")
    fireEvent.click(screen.getByRole("button", { name: "承認する" }))
    await waitFor(() => expect(approveBindMock).toHaveBeenCalledWith(expect.anything(), DIR, "~/.doggies/repos/x/o/r"))
    expect(await screen.findByTestId("plugin-action-grant-tools")).toBeTruthy()
  })

  it("道具が動かなかった（拒否）とき、理由を出して許可の提案へ進まない", async () => {
    listToolGrantsMock.mockResolvedValue({})
    invokePluginToolMock.mockRejectedValue(new Error("approval_unavailable"))
    render(<PluginActionsSection projectDir={DIR} actions={[ACTION]} disabled={false} />)
    fireEvent.change(screen.getByLabelText("GitHub の repo"), { target: { value: "github.com/o/r" } })
    fireEvent.click(screen.getByRole("button", { name: "確認して実行" }))
    fireEvent.click(screen.getByRole("button", { name: "実行する" }))
    expect((await screen.findByRole("alert")).textContent).toContain("approval_unavailable")
    expect(screen.queryByTestId("plugin-action-grant-tools")).toBeNull()
  })

  it("現在の許可を引数の先頭ごとにまとめて出し、1 行だけ取り消せる（AC-5）", async () => {
    listToolGrantsMock.mockResolvedValue({ "fx:read-a": [["github.com/o/r"]], "fx:write-b": [["github.com/o/r"]], "other:x": [["y"]] })
    revokeToolMock.mockResolvedValue(undefined)
    render(<PluginActionsSection projectDir={DIR} actions={[ACTION]} disabled={false} />)
    const granted = await screen.findByTestId("plugin-action-granted")
    expect(granted.textContent).toContain("github.com/o/r")
    expect(granted.textContent).toContain("fx:read-a")
    expect(granted.textContent).not.toContain("other:x")
    fireEvent.click(screen.getAllByRole("button", { name: "取り消す" })[0])
    await waitFor(() => expect(revokeToolMock).toHaveBeenCalledWith(expect.anything(), DIR, "fx:read-a", ["github.com/o/r"]))
    await waitFor(() => expect(listToolGrantsMock).toHaveBeenCalledTimes(2))
  })
})
