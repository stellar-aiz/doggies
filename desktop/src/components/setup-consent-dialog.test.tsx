// @vitest-environment jsdom
// SetupConsentDialog（#1009）の回帰テスト。
// - 「あとで」を押すとダイアログが閉じ、giveConsent は呼ばれない
// - 一度「あとで」した後は consentGiven のまま変わらず、再表示されない（同一マウント中）
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"

const { useSetupStateMock } = vi.hoisted(() => ({
  useSetupStateMock: vi.fn(),
}))

vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: useSetupStateMock,
}))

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

  it("「開始する」を押すと giveConsent が呼ばれる", () => {
    const giveConsent = vi.fn()
    useSetupStateMock.mockReturnValue({ consentGiven: false, giveConsent })
    render(<SetupConsentDialog />)

    fireEvent.click(screen.getByText("開始する"))

    expect(giveConsent).toHaveBeenCalledTimes(1)
  })
})
