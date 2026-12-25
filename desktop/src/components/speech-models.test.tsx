// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import { SpeechModels } from "./speech-models"

const core = vi.hoisted(() => vi.fn())
vi.mock("@/lib/speech-models", () => ({ speechModels: core }))
afterEach(() => { cleanup(); core.mockReset() })

const model = {
  id: "extra", repo: "example/speech", revision: "abcdef1234", kind: "added",
  languages: ["en"], size: 1048576, ready: true, license: "Apache-2.0", loader: "parakeet",
}
const inventory = { rows: [model], selected: {} }
async function openPanel() {
  render(<SpeechModels reload={vi.fn()} />)
  fireEvent.click(screen.getByText(/高度な設定/))
  await screen.findByText("端末のモデル")
}

it("言語別に選択し、選択中は削除させない", async () => {
  core.mockResolvedValueOnce(inventory).mockResolvedValueOnce({ ...inventory, selected: { en: model.id } })
  await openPanel()
  const [ja, en] = screen.getAllByRole("combobox")
  expect(ja.querySelectorAll("option")).toHaveLength(1)
  fireEvent.change(en, { target: { value: model.id } })
  await screen.findByText(/選択中。/)
  expect(core).toHaveBeenCalledWith("choose", { language: "en", id: model.id })
  expect(screen.queryByText("削除")).toBeNull()
})

it("解放容量と確認を表示し、確認した1件だけを削除する", async () => {
  core.mockResolvedValueOnce(inventory).mockResolvedValueOnce({ rows: [], selected: {} })
  await openPanel()
  fireEvent.click(screen.getByText("削除"))
  expect(screen.getByText(/解放見込み 1.0 MiB/)).toBeTruthy()
  expect(core).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText("削除する"))
  await waitFor(() => expect(screen.queryByText(model.repo)).toBeNull())
  expect(core).toHaveBeenCalledWith("remove", { id: model.id, confirm: model.id })
})

it("取得前に配布情報を確認し、失敗後も同じ版の取得を再試行できる", async () => {
  core.mockResolvedValueOnce({ rows: [], selected: {} }).mockResolvedValueOnce({ candidates: [model] })
    .mockRejectedValueOnce(new Error("通信断")).mockResolvedValueOnce(inventory)
  await openPanel()
  fireEvent.change(screen.getByRole("textbox"), { target: { value: model.repo } })
  fireEvent.click(screen.getByText("確認"))
  await screen.findByText(/Apache-2.0/)
  expect(core).toHaveBeenCalledTimes(2)
  fireEvent.click(screen.getByText("ダウンロード"))
  expect((await screen.findByRole("alert")).textContent).toBe("通信断")
  fireEvent.click(screen.getByText("ダウンロード"))
  await screen.findByText("削除")
  expect(core).toHaveBeenLastCalledWith("install", expect.objectContaining({ revision: model.revision, id: model.id }), expect.any(Function))
})
