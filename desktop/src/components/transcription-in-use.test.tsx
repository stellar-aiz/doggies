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
    await renderWith(both("onnxruntime:haas-ja-v1.5-int8", "Haas-ja v1.5 INT8"))
    expect(screen.getByText("文字起こしの手段")).toBeTruthy()
    expect(screen.getAllByText("Haas-ja v1.5 INT8")).toHaveLength(2)
    expect(screen.getByText("日本語の会議")).toBeTruthy()
    expect(screen.getByText("英語の会議")).toBeTruthy()
    // 選ばせるボタンは無い。モデルが揃っていても「ファイルから入れる」だけは出す（#59: plugin を入れ直せる）
    expect(screen.queryAllByRole("button").map((b) => b.textContent)).toEqual(["ファイルから入れる"])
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
    core.get.mockResolvedValue(both("onnxruntime:haas-ja-v1.5-int8", "Haas-ja v1.5 INT8"))
    core.choose.mockResolvedValue("C:/deps-pack")
    core.fromPack.mockImplementation(async (_pack: string, options: {
      onEvent: (e: unknown) => void
      onClose: (exit: { code: number | null; signal: number | null }) => void
    }) => {
      options.onEvent({ event: "stream_started", payload: {} })
      options.onEvent({ event: "asset_queued", payload: { asset: "onnx:haas-ja-v1.5-int8" } })
      options.onEvent({ event: "asset_download_started", payload: { asset: "onnx:haas-ja-v1.5-int8" } })
      options.onEvent({ event: "asset_download_completed", payload: { asset: "onnx:haas-ja-v1.5-int8" } })
      options.onEvent({ event: "setup_completed", payload: { succeeded: ["onnx:haas-ja-v1.5-int8"], failed: [] } })
      options.onClose({ code: 0, signal: null })
    })
    render(<TranscriptionInUseCard />)
    await act(async () => {})

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(core.fromPack).toHaveBeenCalledWith("C:/deps-pack", expect.objectContaining({ repoRoot: "/repo" }))
    expect(screen.getByText("音声認識モデルを入れました。")).toBeTruthy()
    expect(screen.getAllByText("Haas-ja v1.5 INT8")).toHaveLength(2)
  })

  it("#59 AC-7: モデルが揃っていても入れ直せ、入れた plugin の名前と版を出す", async () => {
    core.get.mockResolvedValue(both("onnxruntime:haas-ja-v1.5-int8", "Haas-ja v1.5 INT8"))
    core.choose.mockResolvedValue("C:/deps-pack-v2")
    core.fromPack.mockImplementation(async (_pack: string, options: {
      onEvent: (e: unknown) => void
      onClose: (exit: { code: number | null; signal: number | null }) => void
    }) => {
      options.onEvent({ event: "stream_started", payload: {} })
      options.onEvent({ event: "asset_queued", payload: { asset: "onnx:haas-ja-v1.5-int8" } })
      options.onEvent({ event: "asset_queued", payload: { asset: "plugin:duediligence@0.3.0" } })
      options.onEvent({ event: "asset_download_started", payload: { asset: "plugin:duediligence@0.3.0" } })
      options.onEvent({ event: "asset_download_completed", payload: { asset: "plugin:duediligence@0.3.0" } })
      options.onEvent({
        event: "setup_completed",
        payload: { succeeded: ["onnx:haas-ja-v1.5-int8", "plugin:duediligence@0.3.0"], failed: [] },
      })
      options.onClose({ code: 0, signal: null })
    })
    render(<TranscriptionInUseCard />)
    await act(async () => {})

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(core.fromPack).toHaveBeenCalledWith("C:/deps-pack-v2", expect.objectContaining({ repoRoot: "/repo" }))
    const list = screen.getByRole("list", { name: "入れた plugin" })
    expect(list.textContent).toBe("plugin duediligence 0.3.0 を入れました。")
    // モデルは揃っていて写していないので「入れました」とは言わない（#59 レビュー）
    expect(screen.queryByText("音声認識モデルを入れました。")).toBeNull()
  })

  it("#59: モデルを写し、plugin だけ断られたら、モデルを入れたことと断られた理由の両方を出す", async () => {
    core.get.mockResolvedValue(both(null, null))
    core.choose.mockResolvedValue("C:/deps-pack")
    core.fromPack.mockImplementation(async (_pack: string, options: {
      onEvent: (e: unknown) => void
      onClose: (exit: { code: number | null; signal: number | null }) => void
    }) => {
      options.onEvent({ event: "stream_started", payload: {} })
      options.onEvent({ event: "asset_queued", payload: { asset: "onnx:haas-ja-v1.5-int8" } })
      options.onEvent({ event: "asset_download_started", payload: { asset: "onnx:haas-ja-v1.5-int8" } })
      options.onEvent({ event: "asset_download_completed", payload: { asset: "onnx:haas-ja-v1.5-int8" } })
      options.onEvent({ event: "asset_download_failed", payload: { asset: "plugin:foo@1.0", error: "名前が違います（pack_name_mismatch）" } })
      options.onEvent({ event: "setup_completed", payload: { succeeded: ["onnx:haas-ja-v1.5-int8"], failed: ["plugin:foo@1.0"] } })
      options.onClose({ code: 1, signal: null })
    })
    render(<TranscriptionInUseCard />)
    await act(async () => {})

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(screen.getByText("音声認識モデルを入れました。")).toBeTruthy()
    expect(screen.getByRole("alert").textContent).toContain("pack_name_mismatch")
  })

  it("#55: 入れられなかったら理由を出す", async () => {
    core.get.mockResolvedValue(both(null, null))
    core.choose.mockResolvedValue("C:/empty")
    core.fromPack.mockImplementation(async (_pack: string, options: {
      onEvent: (e: unknown) => void
      onClose: (exit: { code: number | null; signal: number | null }) => void
    }) => {
      options.onEvent({ event: "stream_started", payload: {} })
      options.onEvent({ event: "asset_download_failed", payload: { asset: "onnx:haas-ja-v1.5-int8", error: "依存パックにモデルのファイルがありません" } })
      options.onEvent({ event: "setup_completed", payload: { succeeded: [], failed: ["onnx:haas-ja-v1.5-int8"] } })
      options.onClose({ code: 1, signal: null })
    })
    render(<TranscriptionInUseCard />)
    await act(async () => {})

    await act(async () => { fireEvent.click(screen.getByText("ファイルから入れる")) })

    expect(screen.getByRole("alert").textContent).toContain("依存パックにモデルのファイルがありません")
  })
})
