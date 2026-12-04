// @vitest-environment jsdom
// #1744: エラー本文の改行が画面で潰れないことの回帰テスト。
// CLI 側のエラー文言は `startup_failure_message`（#1747）のように「見出し + 終了コード +
// stderr 末尾」を単一改行で並べた複数行テキストになる。これを MarkdownText（remarkGfm のみ・
// `remark-breaks` 無し）へ流すと CommonMark どおり段落内の改行が空白へ潰れ、真因が UI 上だけ
// 消える。Tauri アプリのため画面キャプチャ経路が使えず、[UI] 相当の観測も本 DOM テストで担保する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"

vi.mock("@/lib/reveal", () => ({ openInFileManager: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ getAppLogDir: vi.fn(async () => "/tmp/logs") }))

import { TurnErrorNotice, TurnReply } from "@/components/ai-agent/turn-error-notice"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

// #1747 が実際に組む形（`SubprocessStderr.startup_failure_message`）を
// `formatTurnErrorMessage` に通した後の文字列。
const MULTILINE = [
  "エラーが発生しました: 録音デバイスが見つかりません。",
  "  終了コード: 1",
  "  whisper-stream の stderr（末尾 2 行）:",
  "    load_backend: loaded Metal backend",
  "    init: found 0 capture devices",
  "",
  "このエラーが解決しない場合は、下のボタンでログフォルダを開いて開発者に共有してください。",
].join("\n")

// 改行を保った 1 つのテキストノードとして本文を抱えている要素を探す。
function findPreservedTextHolder(container: HTMLElement): HTMLElement | undefined {
  return Array.from(container.querySelectorAll<HTMLElement>("*")).find(
    (el) => el.children.length === 0 && el.textContent === MULTILINE,
  )
}

describe("TurnErrorNotice の複数行エラー本文（#1744 / #1747）", () => {
  it("改行を保ったまま 1 要素に描く（段落内改行が空白へ潰れない）", () => {
    const { container } = render(<TurnErrorNotice text={MULTILINE} projectDir="/tmp/project" />)

    const holder = findPreservedTextHolder(container)
    expect(holder).toBeTruthy()
    // Markdown 経路だと "…見つかりません。 終了コード: 1 …" と空白へ潰れるため、
    // 元の文字列と完全一致することが「潰れていない」ことの証拠になる。
    expect(holder!.textContent).toBe(MULTILINE)
  })

  it("本文要素が改行を視覚的に保つ指定を持つ（pre 相当 / white-space: pre-wrap）", () => {
    const { container } = render(<TurnErrorNotice text={MULTILINE} projectDir="/tmp/project" />)

    const holder = findPreservedTextHolder(container)!
    const preservesWhitespace =
      holder.tagName === "PRE" ||
      /whitespace-pre/.test(holder.className) ||
      /pre-wrap|pre-line|\bpre\b/.test(holder.style.whiteSpace)
    expect(preservesWhitespace).toBe(true)
  })

  it("ログフォルダを開く 2 つのボタンは従来どおり出る", () => {
    render(<TurnErrorNotice text={MULTILINE} projectDir="/tmp/project" />)

    expect(screen.getByRole("button", { name: "アプリログを開く" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "RunLog を開く" })).toBeTruthy()
  })
})

describe("TurnReply の分岐", () => {
  it("エラーでない応答は従来どおり Markdown として描く（整形済みテキスト化しない）", () => {
    const { container } = render(<TurnReply text="**強調**された応答" projectDir="/tmp/project" />)

    expect(container.querySelector("strong")?.textContent).toBe("強調")
  })

  it("エラー応答は改行を保ち、ログフォルダのボタンを添える", () => {
    const { container } = render(<TurnReply text={MULTILINE} isError projectDir="/tmp/project" />)

    expect(findPreservedTextHolder(container)).toBeTruthy()
    expect(screen.getByRole("button", { name: "アプリログを開く" })).toBeTruthy()
  })
})
