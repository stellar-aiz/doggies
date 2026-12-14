// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import { StageModels } from "./stage-models"

const api = vi.hoisted(() => ({ list: vi.fn(), save: vi.fn(), notify: vi.fn(), choices: vi.fn() }))
vi.mock("@tauri-apps/api/event", () => ({ emitTo: api.notify }))
vi.mock("@/lib/user-settings", () => ({ setStageModel: api.save }))
vi.mock("@/lib/models", () => ({
  availableModels: api.choices,
  listStageModels: api.list,
}))
afterEach(() => { cleanup(); vi.resetAllMocks() })

const initial = { dog: "husky", stage: "chat", model: "opus", default_model: "opus", source: "frontmatter" }

async function openSettings(initial: "claude" | "codex" = "claude") {
  render(<StageModels initial={initial} saving={false} pending={vi.fn()} />)
  expect(api.choices).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText("高度な設定"))
  return screen.findByRole("button", { name: /チャット/ })
}

it("候補の選択ですぐ保存し、Doggies に任せると更新後の既定に戻る", async () => {
  api.list.mockResolvedValueOnce([initial])
    .mockResolvedValueOnce([{ ...initial, model: "sonnet", source: "user" }])
    .mockResolvedValueOnce([{ ...initial, model: "new-default", default_model: "new-default" }])
  api.choices.mockResolvedValue(["opus", "sonnet"])
  const trigger = await openSettings()
  expect(screen.queryByRole("textbox")).toBeNull()
  fireEvent.click(trigger)
  fireEvent.click(screen.getByText("sonnet"))
  await screen.findByText("個人指定 1 件")
  expect(screen.queryByRole("dialog")).toBeNull()
  expect(api.save).toHaveBeenCalledWith(expect.any(String), "claude", "husky-chat", "sonnet")
  fireEvent.click(trigger)
  fireEvent.click(screen.getByText("Doggies に任せる"))
  await screen.findByText("new-default")
  expect(api.notify).toHaveBeenCalledTimes(2)
  expect(api.save).toHaveBeenLastCalledWith(expect.any(String), "claude", "husky-chat", "")
  expect(screen.queryByText("個人指定 1 件")).toBeNull()
})

it("候補の取得失敗時も直接入力でき、再取得後に候補外の注意を表示する", async () => {
  api.list.mockResolvedValueOnce([initial])
    .mockResolvedValueOnce([{ ...initial, model: "future-model", source: "user" }])
  api.choices.mockRejectedValueOnce(new Error()).mockResolvedValue(["opus", "sonnet"])
  const trigger = await openSettings()
  fireEvent.click(trigger)
  fireEvent.click(screen.getByText("その他を入力…"))
  const field = screen.getByRole("textbox")
  fireEvent.change(field, { target: { value: " " } })
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "保存" }).disabled).toBe(true)
  fireEvent.change(field, { target: { value: " future-model " } })
  expect(screen.queryByText(/候補にありません/)).toBeNull()
  expect(api.save).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText("保存"))
  await screen.findByText("future-model")
  expect(api.save).toHaveBeenCalledWith(expect.any(String), "claude", "husky-chat", "future-model")
  fireEvent.click(screen.getByText("再取得"))
  await screen.findByText(/指定モデルが候補にありません/)
  expect(screen.queryByText(/既定モデルが候補にありません/)).toBeNull()
})

it("Codex で既定と個人指定の候補外を区別し、保存に失敗しても表示値を維持する", async () => {
  api.list.mockResolvedValue([{ ...initial, default_model: "old", model: "custom", source: "user" }])
  api.choices.mockResolvedValue(["gpt-6-luna"])
  api.save.mockRejectedValue(new Error("書き込み失敗"))
  const trigger = await openSettings("codex")
  await screen.findByText(/既定モデルが候補にありません/)
  expect(screen.getByText(/指定モデルが候補にありません/)).toBeTruthy()
  fireEvent.click(trigger)
  fireEvent.click(screen.getByText("gpt-6-luna"))
  await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("書き込み失敗"))
  expect(api.save).toHaveBeenCalledWith(expect.any(String), "codex", "husky-chat", "gpt-6-luna")
  expect(trigger.textContent).toBe("custom")
  expect(api.notify).not.toHaveBeenCalled()
})
