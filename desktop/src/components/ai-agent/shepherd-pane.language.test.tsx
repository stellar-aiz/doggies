import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #1732 AC-1 の代替検証。desktop（Tauri）は WKWebView へ合成入力が届かず UI 遷移を自動化
// できないため、スクリーンショット証跡とは別に
// 開始前カードを実レンダリングし「言語コントロールが在り、既定が日本語」を機械で固定する。
// あわせて UI → provider → runShepherdListen の配線（選んだ言語が listen へ届く）まで通す
// （lib/shepherd.test.ts が見るのは runShepherdListen 以降の args だけなので、その手前を埋める）。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: "/proj/a" }),
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))

vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({ states: { shepherd: { phase: "completed", assets: {} }, husky: { phase: "completed", assets: {} } }, consentGiven: true, giveConsent: vi.fn() }),
}))

vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

const { runShepherdListenMock } = vi.hoisted(() => ({
  runShepherdListenMock: vi.fn(() => ({ stop: vi.fn(), kill: vi.fn() })),
}))

vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
vi.mock("@/lib/shepherd", () => ({
  runShepherdListen: runShepherdListenMock,
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", () => ({
  listMinutes: vi.fn(async () => []),
  readProjectFile: vi.fn(async () => ""),
  writeProjectFile: vi.fn(),
}))

import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"
import { ListenSessionProvider } from "@/hooks/listen-session-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"

window.HTMLElement.prototype.scrollIntoView = vi.fn()

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const renderPane = () =>
  render(
    <ListenSessionProvider>
      <MinutesJobProvider><PostMeetingExtrasProvider>
      <MinutesCorrectChatProvider>
        <ShepherdPane />
      </MinutesCorrectChatProvider>
      </PostMeetingExtrasProvider></MinutesJobProvider>
    </ListenSessionProvider>
  )

/** 開始前カードの言語コントロール（2 値の segmented）。 */
const languageGroup = () => screen.getByRole("group", { name: "聴取する言語" })

const languageButton = (label: string) => within(languageGroup()).getByRole("button", { name: label })

describe("ShepherdPane 開始前カードの聴取言語（#1732）", () => {
  it("AC-1: 日本語 / English を選べ、既定は日本語が選択されている", () => {
    renderPane()
    expect(languageButton("日本語").getAttribute("aria-pressed")).toBe("true")
    expect(languageButton("English").getAttribute("aria-pressed")).toBe("false")
    const launch = screen.getByRole("button", { name: "この場の会議を聴く" })
    expect(launch.querySelector("svg")).toBeTruthy()
    expect(launch.className).not.toContain("aui-rainbow-solid")
    expect(launch.className).toContain("bg-primary")
    expect(screen.getByText("聴取する言語").closest("div")?.className).not.toContain("border")
  })

  it("AC-1: English を選ぶと選択状態が入れ替わる", () => {
    renderPane()
    fireEvent.click(languageButton("English"))
    expect(languageButton("English").getAttribute("aria-pressed")).toBe("true")
    expect(languageButton("日本語").getAttribute("aria-pressed")).toBe("false")
  })

  it("選んだ言語が listen の起動オプションへ渡る（UI → provider → runShepherdListen）", async () => {
    renderPane()
    await waitFor(() => expect(screen.getByRole("button", { name: /この場の会議を聴く/ }).hasAttribute("disabled")).toBe(false))
    fireEvent.click(languageButton("English"))
    fireEvent.click(screen.getByRole("button", { name: /この場の会議を聴く/ }))
    expect(runShepherdListenMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    expect(runShepherdListenMock).toHaveBeenCalledTimes(1)
    expect(runShepherdListenMock).toHaveBeenCalledWith(
      expect.objectContaining({ projectDir: "/proj/a", language: "en" })
    )
  })

  it("何も触らなければ ja で起動する（従来挙動）", async () => {
    renderPane()
    await waitFor(() => expect(screen.getByRole("button", { name: /この場の会議を聴く/ }).hasAttribute("disabled")).toBe(false))
    fireEvent.click(screen.getByRole("button", { name: /この場の会議を聴く/ }))
    expect(runShepherdListenMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    expect(runShepherdListenMock).toHaveBeenCalledWith(expect.objectContaining({ language: "ja" }))
  })
})

describe("ShepherdPane 開始前カードの主ボタン（#2586）", () => {
  it("AC-1/AC-2: 主ボタンがカードの先頭で塗りつぶし、オンライン参加はその下にある", async () => {
    renderPane()
    const launch = screen.getByRole("button", { name: "この場の会議を聴く" })
    const join = screen.getByRole("button", { name: "オンラインで参加" })
    const card = launch.closest(".rounded-2xl") as HTMLElement
    expect(within(card).getAllByRole("button")[0]).toBe(launch)
    expect(launch.compareDocumentPosition(join) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    await waitFor(() => expect(launch.hasAttribute("disabled")).toBe(false))
  })
})

describe("ShepherdPane 開始前カードの構成（#3159）", () => {
  it("#3185: 会議中の文字起こしと助言の切り替えは無く、助言の指定を渡さずに始める", async () => {
    renderPane()
    expect(screen.queryByText("詳細設定")).toBeNull()
    expect(screen.queryByText("文字起こしのタイミング")).toBeNull()
    expect(screen.queryByRole("switch", { name: "会議中のアドバイス" })).toBeNull()
    expect(screen.queryByText("文字起こしの手段")).toBeNull()
    const launch = screen.getByRole("button", { name: "この場の会議を聴く" })
    await waitFor(() => expect(launch.hasAttribute("disabled")).toBe(false))
    fireEvent.click(launch)
    expect(runShepherdListenMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    expect(runShepherdListenMock).toHaveBeenCalledTimes(1)
  })

  it("AC-4: 会議 URL と参加ボタンは 1 つの枠で、URL を貼ると主ボタンと同じ塗りつぶしになる", async () => {
    renderPane()
    const join = screen.getByRole("button", { name: "オンラインで参加" })
    const url = screen.getByRole("textbox", { name: "会議URL" })
    expect(url.parentElement?.contains(join)).toBe(true)
    expect(url.parentElement?.className).toContain("border")
    await waitFor(() => expect(screen.getByRole("button", { name: "この場の会議を聴く" }).hasAttribute("disabled")).toBe(false))
    expect(join.hasAttribute("disabled")).toBe(true)
    expect(join.className.split(" ")).toContain("bg-muted")
    expect(join.className.split(" ")).not.toContain("bg-primary")

    fireEvent.change(url, { target: { value: "https://teams.microsoft.com/l/meetup-join/abc" } })
    expect(join.hasAttribute("disabled")).toBe(false)
    expect(join.className.split(" ")).toContain("bg-primary")
    expect(join.className.split(" ")).not.toContain("bg-muted")
    fireEvent.click(languageButton("English"))
    fireEvent.click(join)
    expect(screen.getByText("/proj/a")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "キャンセル" }))
    expect(runShepherdListenMock).not.toHaveBeenCalled()
    expect((url as HTMLInputElement).value).toBe("https://teams.microsoft.com/l/meetup-join/abc")
    fireEvent.click(join)
    fireEvent.click(screen.getByRole("button", { name: "聞き取りを開始" }))
    expect(runShepherdListenMock).toHaveBeenCalledTimes(1)
    expect(runShepherdListenMock).toHaveBeenCalledWith(expect.objectContaining({
      projectDir: "/proj/a", language: "en", joinUrl: "https://teams.microsoft.com/l/meetup-join/abc",
    }))
  })

  it("対応していない URL（Zoom など）では参加ボタンを押せず、理由が出る条件になる", async () => {
    renderPane()
    const join = screen.getByRole("button", { name: "オンラインで参加" })
    const url = screen.getByRole("textbox", { name: "会議URL" })
    await waitFor(() => expect(screen.getByRole("button", { name: "この場の会議を聴く" }).hasAttribute("disabled")).toBe(false))

    fireEvent.change(url, { target: { value: "https://zoom.us/j/123456789" } })
    expect(join.hasAttribute("disabled")).toBe(true)
    expect(join.className.split(" ")).toContain("bg-muted")
    expect(join.className.split(" ")).not.toContain("bg-primary")
    expect(join.parentElement?.getAttribute("tabindex")).toBe("0")
    fireEvent.click(join)
    expect(screen.queryByRole("button", { name: "聞き取りを開始" })).toBeNull()

    fireEvent.change(url, { target: { value: "https://meet.google.com/abc-defg-hij" } })
    expect(join.hasAttribute("disabled")).toBe(false)
    expect(join.parentElement?.getAttribute("tabindex")).toBe("-1")
  })
})

const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>
