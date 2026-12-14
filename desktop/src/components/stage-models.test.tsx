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

it("候補取得の失敗と候補外を区別し、個人指定と解除は保存した時だけ反映する", async () => {
  api.list.mockResolvedValueOnce([initial])
    .mockResolvedValueOnce([{ ...initial, model: "future-model", source: "user" }])
    .mockResolvedValueOnce([{ ...initial, model: "new-default", default_model: "new-default" }])
  api.choices.mockRejectedValueOnce(new Error()).mockResolvedValue(["opus", "sonnet"])
  render(<StageModels initial="claude" saving={false} pending={vi.fn()} />)
  expect(api.choices).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText("高度な設定"))
  const field = await screen.findByRole<HTMLInputElement>("combobox")
  expect(field.disabled).toBe(true)
  fireEvent.click(screen.getByText("自分で指定する"))
  fireEvent.change(field, { target: { value: "future-model" } })
  expect(screen.queryByText(/候補にありません/)).toBeNull()
  fireEvent.click(screen.getByText("再取得"))
  await screen.findByText(/指定モデルが候補にありません/)
  expect(screen.queryByText(/既定モデルが候補にありません/)).toBeNull()
  expect(api.save).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText("保存"))
  await waitFor(() => expect(api.notify).toHaveBeenCalledTimes(1))
  expect(api.save).toHaveBeenCalledWith(expect.any(String), "claude", "husky-chat", "future-model")
  fireEvent.click(screen.getByText("Doggies に任せる"))
  expect(api.save).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText("保存"))
  await screen.findByText("new-default")
  expect(api.notify).toHaveBeenCalledTimes(2)
  expect(api.save).toHaveBeenLastCalledWith(expect.any(String), "claude", "husky-chat", "")
  expect(field.value).toBe("")
  expect(field.disabled).toBe(true)
})

it("Codex の既定と保存済みの指定が両方とも候補外なら、それぞれの注意を表示する", async () => {
  api.list.mockResolvedValue([{ ...initial, default_model: "old", model: "custom", source: "user" }])
  api.choices.mockResolvedValue(["gpt-6-luna"])
  render(<StageModels initial="codex" saving={false} pending={vi.fn()} />)
  fireEvent.click(screen.getByText("高度な設定"))
  await screen.findByText(/既定モデルが候補にありません/)
  expect(screen.getByText(/指定モデルが候補にありません/)).toBeTruthy()
  const field = screen.getByRole<HTMLInputElement>("combobox")
  expect(field.value).toBe("custom")
  fireEvent.change(field, { target: { value: "gpt-6-luna" } })
  expect(screen.queryByText(/指定モデルが候補にありません/)).toBeNull()
  fireEvent.change(field, { target: { value: " " } })
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "保存" }).disabled).toBe(true)
  expect(api.save).not.toHaveBeenCalled()
})
