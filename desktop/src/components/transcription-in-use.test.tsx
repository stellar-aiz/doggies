// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { TranscriptionInUse } from "@/lib/user-settings"
import { TranscriptionInUseCard } from "./transcription-in-use"

const core = vi.hoisted(() => ({ get: vi.fn(), choose: vi.fn(), fromPack: vi.fn() }))

vi.mock("@/lib/repoRoot", () => ({ REPO_ROOT: "/repo" }))
vi.mock("@/lib/user-settings", () => ({ getTranscriptionInUse: core.get }))
vi.mock("@/lib/dialog", () => ({ chooseDirectory: core.choose }))
vi.mock("@/lib/setup", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/setup")>()),
  runSetupFromPack: core.fromPack,
}))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

async function renderWith(found: TranscriptionInUse[] | Error) {
  if (found instanceof Error) core.get.mockRejectedValue(found)
  else core.get.mockResolvedValue(found)
  render(<TranscriptionInUseCard />)
  await act(async () => {})
}

const both = (recognizer: string | null, modelName: string | null): TranscriptionInUse[] => [
  { language: "ja", recognizer, modelName },
  { language: "en", recognizer, modelName },
]

describe("TranscriptionInUseCard（#3172）", () => {
  it("AC-5: 選択肢を出さず、会議の言語ごとにいま使われるモデルを出す", async () => {
    await renderWith(both("transcribe-cpp:qwen3-asr-0.6b", "Qwen3-ASR 0.6B Q5_K_M"))
    expect(screen.getByText("文字起こしの手段")).toBeTruthy()
    expect(screen.getAllByText("Qwen3-ASR 0.6B Q5_K_M")).toHaveLength(2)
    expect(screen.getByText("日本語の会議")).toBeTruthy()
    expect(screen.getByText("英語の会議")).toBeTruthy()
    expect(screen.queryAllByRole("button")).toHaveLength(0)
  })

  it("モデルを持たない手段は OS 内蔵の認識と出す", async () => {
    await renderWith(both("doggies-speech", null))
    expect(screen.getAllByText("OS 内蔵の認識")).toHaveLength(2)
  })

  it("そろっている手段が無ければ、取得を促す", async () => {
    await renderWith(both(null, null))
    expect(screen.getAllByText("使える手段がありません（モデルを取得してください）")).toHaveLength(2)
  })

  it("読めなければ何も出さない（文字起こしは Core の決まりどおりに動く）", async () => {
    await renderWith(new Error("old core"))
    expect(screen.queryByText("文字起こしの手段")).toBeNull()
  })

  it("#55 AC-8: 未取得なら「ファイルから入れる」を出し、入れ終えたら読み直して準備済みを出す", async () => {
    core.get.mockResolvedValueOnce(both(null, null))
    core.get.mockResolvedValue(both("transcribe-cpp:qwen3-asr-0.6b", "Qwen3-ASR 0.6B Q5_K_M"))
    core.choose.mockResolvedValue("C:/deps-pack")
    core.fromPack.mockImplementation(async (_pack: string, options: {
      onEvent: (e: unknown) => void
      onClose: (exit: { code: number | null; signal: number | null }) => void
    }) => {
      options.onEvent({ event: "stream_started", payload: {} })
      options.onEvent({ event: "setup_completed", payload: { succeeded: ["gguf:qwen3-asr-0.6b"], failed: [] } })
      options.onClose({ code: 0, signal: null })
    })
    render(<TranscriptionInUseCard />)
    await act(async () => {})

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(core.fromPack).toHaveBeenCalledWith("C:/deps-pack", expect.objectContaining({ repoRoot: "/repo" }))
    expect(screen.getByText("音声認識モデルを入れました。")).toBeTruthy()
    expect(screen.getAllByText("Qwen3-ASR 0.6B Q5_K_M")).toHaveLength(2)
  })

  it("#55: 入れられなかったら理由を出す", async () => {
    core.get.mockResolvedValue(both(null, null))
    core.choose.mockResolvedValue("C:/empty")
    core.fromPack.mockImplementation(async (_pack: string, options: {
      onEvent: (e: unknown) => void
      onClose: (exit: { code: number | null; signal: number | null }) => void
    }) => {
      options.onEvent({ event: "stream_started", payload: {} })
      options.onEvent({ event: "asset_download_failed", payload: { asset: "gguf:qwen3-asr-0.6b", error: "依存パックにモデルのファイルがありません" } })
      options.onEvent({ event: "setup_completed", payload: { succeeded: [], failed: ["gguf:qwen3-asr-0.6b"] } })
      options.onClose({ code: 1, signal: null })
    })
    render(<TranscriptionInUseCard />)
    await act(async () => {})

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(screen.getByRole("alert").textContent).toContain("依存パックにモデルのファイルがありません")
  })
})
