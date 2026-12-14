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
afterEach(cleanup)

it("候補取得が失敗しても直接指定でき、保存時と解除時にメイン画面へ通知する", async () => {
  const initial = { dog: "husky", stage: "chat", model: "opus", default_model: "opus", source: "frontmatter" }
  api.list.mockResolvedValueOnce([initial])
    .mockResolvedValueOnce([{ ...initial, model: "future-model", source: "user" }])
    .mockResolvedValueOnce([{ ...initial, model: "new-default", default_model: "new-default" }])
  api.choices.mockRejectedValueOnce(new Error()).mockResolvedValue(["sonnet"])
  api.notify.mockResolvedValue(undefined)
  render(<StageModels initial="claude" saving={false} pending={vi.fn()} />)
  expect(api.choices).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText("高度な設定"))
  const field = await screen.findByPlaceholderText("opus")
  fireEvent.change(field, { target: { value: "future-model" } })
  fireEvent.click(screen.getByText("再取得"))
  await waitFor(() => expect(document.querySelector("option")?.value).toBe("sonnet"))
  fireEvent.click(screen.getByText("保存"))
  await screen.findByText(/指定 future-model/)
  expect(api.save).toHaveBeenCalledWith(expect.any(String), "claude", "husky-chat", "future-model")
  fireEvent.click(screen.getByText("既定に戻す"))
  await waitFor(() => expect(api.notify).toHaveBeenCalledTimes(2))
  expect(api.save).toHaveBeenLastCalledWith(expect.any(String), "claude", "husky-chat", "")
  expect(await screen.findByPlaceholderText("new-default")).toBe(field)
  expect((field as HTMLInputElement).value).toBe("")
})
