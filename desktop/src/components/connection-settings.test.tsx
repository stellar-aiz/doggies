// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import { ConnectionSettings } from "./connection-settings"

const api = vi.hoisted(() => ({ get: vi.fn(), set: vi.fn() }))
vi.mock("@/lib/user-settings", () => ({ getClaudeEndpoint: api.get, setClaudeEndpoint: api.set }))
afterEach(() => { cleanup(); vi.resetAllMocks() })

const url = () => screen.getByLabelText<HTMLInputElement>("Claude の接続先 URL")
const proxy = () => screen.getByLabelText<HTMLInputElement>("Claude のプロキシ")

it("2 欄とも空欄で始まり、保存すると設定済みになり、削除で空欄に戻る", async () => {
  api.get.mockResolvedValue(null)
  api.set.mockResolvedValue(undefined)
  render(<ConnectionSettings />)
  await waitFor(() => expect(url().disabled).toBe(false))
  expect([url().value, proxy().value]).toEqual(["", ""])
  expect(screen.queryByText("設定済み")).toBeNull()

  fireEvent.change(url(), { target: { value: " https://llm-gateway.example.com " } })
  fireEvent.click(screen.getAllByRole("button", { name: "保存" })[0])
  await screen.findByText("設定済み")
  expect(api.set).toHaveBeenCalledWith(expect.any(String), "llm.claude_base_url", "https://llm-gateway.example.com")
  expect(url().value).toBe("https://llm-gateway.example.com")

  fireEvent.click(screen.getByTitle("削除"))
  await waitFor(() => expect(screen.queryByText("設定済み")).toBeNull())
  expect(api.set).toHaveBeenLastCalledWith(expect.any(String), "llm.claude_base_url", "")
  expect(url().value).toBe("")
})

it("保存済みの値を表示し、Core が断った理由を欄の下に出す", async () => {
  api.get.mockImplementation((_root: string, key: string) =>
    Promise.resolve(key === "llm.claude_proxy" ? "http://proxy.example.com:8080" : null))
  api.set.mockRejectedValue(new Error("Claude の接続先 URL は https:// で始まるアドレスを指定してください"))
  render(<ConnectionSettings />)
  await waitFor(() => expect(proxy().value).toBe("http://proxy.example.com:8080"))
  expect(screen.getAllByText("設定済み")).toHaveLength(1)

  fireEvent.change(url(), { target: { value: "llm-gateway.example.com" } })
  fireEvent.click(screen.getAllByRole("button", { name: "保存" })[0])
  expect((await screen.findByRole("alert")).textContent).toContain("https://")
  expect(screen.getAllByText("設定済み")).toHaveLength(1)
})
