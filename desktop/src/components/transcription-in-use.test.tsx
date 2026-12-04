// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { TranscriptionInUse } from "@/lib/user-settings"
import { TranscriptionInUseCard } from "./transcription-in-use"

const core = vi.hoisted(() => ({ get: vi.fn() }))

vi.mock("@/lib/repoRoot", () => ({ REPO_ROOT: "/repo" }))
vi.mock("@/lib/user-settings", () => ({ getTranscriptionInUse: core.get }))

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
})
