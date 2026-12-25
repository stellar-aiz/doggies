// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ActivationStatus } from "@/lib/activation"

const build = vi.hoisted(() => ({ isFatBuild: true }))
const activation = vi.hoisted(() => ({
  runActivationStatus: vi.fn(),
  runActivationImport: vi.fn(),
  bundledDepsPackDir: vi.fn(),
  recordActivation: vi.fn(),
}))
const dialog = vi.hoisted(() => ({ chooseFile: vi.fn() }))
const setup = vi.hoisted(() => ({ consentGiven: false, installFromPack: vi.fn() }))

vi.mock("@/lib/build-channel", () => ({ get isFatBuild() { return build.isFatBuild } }))
vi.mock("@/lib/activation", () => activation)
vi.mock("@/lib/dialog", () => dialog)
vi.mock("@/hooks/useSetupState", () => ({ useSetupState: () => setup }))

import { ActivationGate } from "@/components/activation-gate"

const account = { os: "windows", machine: "PC-001", domain: "CORP", name: "taro" }
const status = (overrides: Partial<ActivationStatus> = {}): ActivationStatus => ({
  allowed: false, account, store: "C:/Users/taro/.doggies/activation", checked_at: "2027-01-15T12:00:00+09:00", files: [],
  ...overrides,
})

beforeEach(() => {
  build.isFatBuild = true
  setup.consentGiven = false
  vi.clearAllMocks()
  activation.bundledDepsPackDir.mockResolvedValue("C:/app/resources/deps-pack")
})
afterEach(cleanup)

describe("ActivationGate", () => {
  it("slim では何も確かめず、子をそのまま描く", () => {
    build.isFatBuild = false
    render(<ActivationGate><p>app</p></ActivationGate>)
    expect(screen.getByText("app")).toBeTruthy()
    expect(activation.runActivationStatus).not.toHaveBeenCalled()
    expect(setup.installFromPack).not.toHaveBeenCalled()
  })

  it("fat で許諾が無ければ、許諾の画面だけを出し、この PC の情報を見せる", async () => {
    activation.runActivationStatus.mockResolvedValue(status({ files: [{ file: "a.json", result: "expired" }] }))
    render(<ActivationGate><p>app</p></ActivationGate>)
    await screen.findByText("利用の許諾が必要です")
    expect(screen.queryByText("app")).toBeNull()
    expect(JSON.parse(screen.getByTestId("activation-account").textContent ?? "")).toEqual(account)
    expect(screen.getByText("期限が切れています。")).toBeTruthy()
    expect(setup.installFromPack).not.toHaveBeenCalled()
  })

  it("ファイルを読み込んで通れば子を描き、同梱の依存パックから依存を入れる", async () => {
    activation.runActivationStatus.mockResolvedValue(status())
    activation.runActivationImport.mockResolvedValue(status({ allowed: true, imported: { result: "ok", stored: "copied", file: "a.json" } }))
    dialog.chooseFile.mockResolvedValue("C:/Users/taro/Downloads/doggieskey-example-20261201.json")
    render(<ActivationGate><p>app</p></ActivationGate>)
    fireEvent.click(await screen.findByText("許諾ファイルを読み込む"))
    await screen.findByText("app")
    expect(activation.runActivationImport).toHaveBeenCalledWith(expect.anything(), "C:/Users/taro/Downloads/doggieskey-example-20261201.json")
    await waitFor(() => expect(setup.installFromPack).toHaveBeenCalledWith("C:/app/resources/deps-pack"))
  })

  it("読み込んだファイルが通らなければ、その理由を出して画面に残る", async () => {
    activation.runActivationStatus.mockResolvedValue(status())
    activation.runActivationImport.mockResolvedValue(
      status({ imported: { result: "account_not_listed", stored: "refused", file: null } }))
    dialog.chooseFile.mockResolvedValue("C:/key.json")
    render(<ActivationGate><p>app</p></ActivationGate>)
    fireEvent.click(await screen.findByText("許諾ファイルを読み込む"))
    await screen.findByText("この PC の情報が、許諾ファイルの一覧にありません。")
    expect(screen.queryByText("app")).toBeNull()
  })

  it("起動時に通れば子を描く。旧同意があっても同梱パックの不足を確認する", async () => {
    setup.consentGiven = true
    activation.runActivationStatus.mockResolvedValue(status({ allowed: true, files: [{ file: "a.json", result: "ok" }] }))
    render(<ActivationGate><p>app</p></ActivationGate>)
    await screen.findByText("app")
    await waitFor(() => expect(setup.installFromPack).toHaveBeenCalledWith("C:/app/resources/deps-pack"))
  })

  it("確かめる処理が結果を返さなければ、通さずに理由を出す", async () => {
    activation.runActivationStatus.mockRejectedValue(new Error("doggies activation closed without a result"))
    render(<ActivationGate><p>app</p></ActivationGate>)
    await screen.findByText(/doggies activation closed without a result/)
    expect(screen.queryByText("app")).toBeNull()
  })
})
