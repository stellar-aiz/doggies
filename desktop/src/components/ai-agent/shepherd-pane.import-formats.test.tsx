import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #1557 AC-10 の代替検証。desktop（Tauri）は WKWebView へ合成入力が届かず UI 遷移を自動化
// できない（docs/history/20260729_desktop-ui-uat-evidence.md）ため、スクリーンショットの代わりに
// 取り込みビューを実レンダリングして「対応形式」の掲示を検証する。
//
// 掲示文字列を完全一致で見る（部分一致にすると、撤去したはずの但し書きが末尾に残っていても
// 気づけない）。受理形式は CLI 側（recordings.py の _INGEST_TEXT_EXTS / _INGEST_AUDIO_EXTS）が正。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"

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

vi.mock("@/lib/chat", () => ({ runShepherdCorrect: vi.fn() }))
vi.mock("@/lib/shepherd", () => ({
  runShepherdListen: vi.fn(),
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: vi.fn(async () => []),
  // 開始前カードの言語トグルの既定（#1732）。lib の実定数と同値。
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

async function openImportView() {
  render(
    <ListenSessionProvider>
      <MinutesJobProvider><PostMeetingExtrasProvider>
      <MinutesCorrectChatProvider>
        <ShepherdPane />
      </MinutesCorrectChatProvider>
      </PostMeetingExtrasProvider></MinutesJobProvider>
    </ListenSessionProvider>
  )
  fireEvent.click(await screen.findByRole("button", { name: "外部の記録から議事録を作成" }))
  return await screen.findByText(/対応形式:/)
}

describe("ShepherdPane 取り込みビューの対応形式（#1557）", () => {
  it("AC-10: 対応形式が .txt .md .vtt .srt .wav と掲示される", async () => {
    const notice = await openImportView()
    // 完全一致で見ることが、そのまま 2 つの受入条件の証明になる:
    //   AC-10 … 但し書き（旧「音声は …_API_KEY が必要」）が 1 文字も残っていない
    //   AC-5 の鏡 … .mp3/.m4a/.aac/.ogg/.flac が取り込み候補として掲示されない
    expect(notice.textContent).toBe("対応形式: .txt .md .vtt .srt .wav")
  })
})

const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>
