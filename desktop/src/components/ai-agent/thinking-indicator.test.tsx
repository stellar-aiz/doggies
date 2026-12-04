// @vitest-environment jsdom
import { afterEach, expect, it } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { ThinkingIndicator } from "./thinking-indicator"

afterEach(cleanup)

const OFFLINE = "ネットワーク接続が切れています。復旧を待っています"

it("#3103 stops the dots and replaces the activity with the offline notice while keeping the elapsed time", () => {
  const { container } = render(<ThinkingIndicator activity="Read" startedAt={Date.now()} offline />)
  expect(screen.getByRole("status").textContent).toBe(OFFLINE)
  expect(container.textContent).not.toContain("🔧")
  expect(container.textContent).toContain("0:00")
  expect(container.querySelector(".animate-bounce")).toBeNull()
})

it("#3103 shows the offline notice even without activity or a start time", () => {
  render(<ThinkingIndicator offline />)
  expect(screen.getByRole("status").textContent).toBe(OFFLINE)
})

it("#3103 keeps the existing working display when offline is not passed", () => {
  const { container } = render(<ThinkingIndicator activity="Read" startedAt={Date.now()} />)
  expect(screen.queryByRole("status")).toBeNull()
  expect(container.textContent).toContain("🔧 Read")
  expect(container.querySelectorAll(".animate-bounce")).toHaveLength(3)
})

it("#3103 replaces the activity with the retry notice and keeps the dots moving", () => {
  const { container } = render(<ThinkingIndicator activity="Read" startedAt={Date.now()} retry={{ attempt: 2, maxAttempts: 10, cause: "no_response" }} />)
  expect(screen.getByRole("status").textContent).toBe("応答を待っています・再試行中（2/10）。ネットワークを確認してください。")
  expect(container.textContent).not.toContain("🔧")
  expect(container.textContent).toContain("0:00")
  expect(container.querySelectorAll(".animate-bounce")).toHaveLength(3)
})

it("#3103 asks to check the network only when the retry cause is the connection", () => {
  render(<ThinkingIndicator retry={{ attempt: 1, maxAttempts: 10, cause: "rate_limit" }} />)
  expect(screen.getByRole("status").textContent).toBe("応答を待っています・再試行中（1/10）。")
  cleanup()
  render(<ThinkingIndicator retry={{ cause: "connection" }} />)
  expect(screen.getByRole("status").textContent).toBe("応答を待っています・再試行中。ネットワークを確認してください。")
})

it("#3103 prefers the offline notice when offline and retrying at once", () => {
  render(<ThinkingIndicator retry={{ attempt: 2, maxAttempts: 10, cause: "no_response" }} offline />)
  expect(screen.getByRole("status").textContent).toBe(OFFLINE)
})
