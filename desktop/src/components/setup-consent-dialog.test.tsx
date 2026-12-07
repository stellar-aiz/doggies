// @vitest-environment jsdom
// SetupConsentDialog（#1009）の回帰テスト。
// - 「あとで」を押すとダイアログが閉じ、giveConsent は呼ばれない
// - 一度「あとで」した後は consentGiven のまま変わらず、再表示されない（同一マウント中）
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"

const { useSetupStateMock, chooseDirectoryMock } = vi.hoisted(() => ({
  useSetupStateMock: vi.fn(),
  chooseDirectoryMock: vi.fn(),
}))

vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: useSetupStateMock,
}))
vi.mock("@/lib/dialog", () => ({ chooseDirectory: chooseDirectoryMock }))

import { SetupConsentDialog } from "./setup-consent-dialog"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe("SetupConsentDialog", () => {
  it("consentGiven が false なら表示される", () => {
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent: vi.fn() })
    render(<SetupConsentDialog />)
    expect(screen.getByText("AI のセットアップ")).toBeTruthy()
  })

  it("consentGiven が true なら表示されない", () => {
    useSetupStateMock.mockReturnValue({ consentGiven: true, giveConsent: vi.fn() })
    render(<SetupConsentDialog />)
    expect(screen.queryByText("AI のセットアップ")).toBeNull()
  })

  it("「あとで」を押すと閉じ、giveConsent は呼ばれない（#1009 AC-1）", () => {
    const giveConsent = vi.fn()
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent })
    render(<SetupConsentDialog />)

    fireEvent.click(screen.getByText("あとで"))

    expect(screen.queryByText("AI のセットアップ")).toBeNull()
    expect(giveConsent).not.toHaveBeenCalled()
  })

  it("公式 plugin の取得とライセンスの段落を出さない（#2946 AC-5）", () => {
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent: vi.fn() })
    render(<SetupConsentDialog />)

    expect(screen.queryByText(/document-skills/)).toBeNull()
    expect(screen.queryByRole("link", { name: "LICENSE" })).toBeNull()
    expect(screen.queryByText(/PPTX/)).toBeNull()
  })

  it("「ダウンロードする」を押すと giveConsent が呼ばれる", () => {
    const giveConsent = vi.fn()
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent })
    render(<SetupConsentDialog />)

    fireEvent.click(screen.getByText("ダウンロードする"))

    expect(giveConsent).toHaveBeenCalledTimes(1)
  })

  it("#55 AC-5: 3 つの操作を出し、説明文にブラウザの記述が無い", () => {
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent: vi.fn(), installFromPack: vi.fn() })
    render(<SetupConsentDialog />)

    for (const label of ["あとで", "ファイルから入れる", "ダウンロードする"]) expect(screen.getByText(label)).toBeTruthy()
    expect(screen.queryByText(/ブラウザ/)).toBeNull()
  })

  it("#55 AC-6: 「ファイルから入れる」で選んだフォルダを installFromPack に渡す", async () => {
    const installFromPack = vi.fn()
    const giveConsent = vi.fn()
    chooseDirectoryMock.mockResolvedValue("C:/deps-pack")
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent, installFromPack })
    render(<SetupConsentDialog />)

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(installFromPack).toHaveBeenCalledWith("C:/deps-pack")
    expect(giveConsent).not.toHaveBeenCalled()
  })

  it("#55 AC-7: フォルダ選択を取り消すとダイアログに戻り、何も始めない", async () => {
    const installFromPack = vi.fn()
    const giveConsent = vi.fn()
    chooseDirectoryMock.mockResolvedValue(null)
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent, installFromPack })
    render(<SetupConsentDialog />)

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(installFromPack).not.toHaveBeenCalled()
    expect(giveConsent).not.toHaveBeenCalled()
    expect(screen.getByText("AI のセットアップ")).toBeTruthy()
  })
})
