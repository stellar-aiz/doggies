// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { BugReportDialog } from "./bug-report-dialog"
import { validRecipient } from "@/lib/bug-report"

const api = vi.hoisted(() => ({ spawn: vi.fn(), open: vi.fn(), reveal: vi.fn().mockResolvedValue(undefined) }))
vi.mock("@/lib/doggies-oneshot", () => ({ spawnOneShot: api.spawn }))
vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: api.open, revealItemInDir: api.reveal }))

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

const project = { name: "架空の案件", path: "/fixtures/project" }
const diagnostics = { version: "0.25", os: "darwin", python: "3.12", runs: [], dependencies: {} }
const preview = { diagnostics, digest: "abc", path: null }

async function start() {
  const user = userEvent.setup()
  render(<BugReportDialog project={project} />)
  await user.click(screen.getByRole("button", { name: "不具合を報告" }))
  await user.type(screen.getByLabelText("開発者のメールアドレス"), "test@example.com")
  await user.type(screen.getByLabelText("説明"), "処理が止まる & ?")
  await user.click(screen.getByText("送付内容を確認"))
  return user
}

it.each([undefined, "completed", "failed"])("診断状態 %s で確認して取り消す", async status => {
  api.spawn.mockResolvedValue({ ...preview, diagnostics: { ...diagnostics, runs: status ? [{ dog: "husky", run_kind: "doctor", status }] : [] } })
  const user = await start()
  expect(screen.getByText(/架空の案件/)).toBeTruthy()
  await user.click(screen.getByText("ZIP の全項目を表示"))
  if (status) expect(screen.getByText(new RegExp(status))).toBeTruthy()
  else expect(screen.getByText(/実行記録がありません/)).toBeTruthy()
  await user.click(screen.getByText("キャンセル"))
  expect(api.spawn).toHaveBeenCalledTimes(1)
  expect(api.open).not.toHaveBeenCalled()
})

it("宛先と説明だけをメーラーへ渡し、失敗しても保持する", async () => {
  api.spawn.mockResolvedValueOnce(preview).mockResolvedValueOnce({ ...preview, path: "/tmp/diagnostics.zip" })
  api.reveal.mockResolvedValue(undefined)
  api.open.mockRejectedValueOnce(new Error("failed"))
  const user = await start()
  await user.click(screen.getByText("確認した内容で ZIP を作成"))
  expect(api.spawn.mock.calls[1][1]).toEqual(["doctor", "report", "--confirm", "abc", "--", project.path])
  await user.click(screen.getByText("ZIP の場所を開く"))
  expect(api.reveal).toHaveBeenCalledWith("/tmp/diagnostics.zip")
  await user.click(screen.getByText("メールを作成"))
  const mail = new URL(api.open.mock.calls[0][0])
  expect(mail.protocol).toBe("mailto:")
  expect(mail.pathname).toBe("test@example.com")
  expect([...mail.searchParams]).toEqual([["subject", "Doggies の不具合報告"], ["body", "処理が止まる & ?"]])
  expect(screen.getByRole("status").textContent).toContain("手動でコピー")
  expect(screen.getByDisplayValue("処理が止まる & ?")).toBeTruthy()
  expect(screen.getByDisplayValue("test@example.com")).toBeTruthy()
})

it("宛先に追加のヘッダーを指定できない", () => {
  expect(validRecipient("report@example.com?bcc=other@example.org")).toBe(false)
  expect(validRecipient("report@example.com\r\nBcc: injected")).toBe(false)
})

it("正常終了の実行も選び直せ、更新・削除時には説明を残して再確認する", async () => {
  const options = [{ key: "chosen", label: "doberman · 2026-01-01 00:00:00 · chat" }]
  const selected = { ...preview, options, digest: "new",
    diagnostics: { ...diagnostics, runs: [{ dog: "doberman", status: "completed" }] } }
  api.spawn.mockResolvedValueOnce({ ...preview, options }).mockResolvedValueOnce(selected)
    .mockResolvedValueOnce({ ...selected, digest: "changed" }).mockRejectedValueOnce(new Error())
  const user = await start()
  await user.selectOptions(screen.getByRole("combobox"), "chosen")
  expect(api.spawn.mock.calls[1][1]).toEqual(["doctor", "report", "--run", "chosen", "--", project.path])
  await user.click(screen.getByText("ZIP の全項目を表示"))
  expect(screen.getByText(/completed/)).toBeTruthy()
  await user.click(screen.getByText("確認した内容で ZIP を作成"))
  expect(api.spawn.mock.calls[2][1]).toEqual(["doctor", "report", "--run", "chosen", "--confirm", "new", "--", project.path])
  expect(screen.getByRole("status").textContent).toContain("更新")
  await user.click(screen.getByText("確認した内容で ZIP を作成"))
  expect(screen.getByRole("status").textContent).toContain("選び直して")
  expect(screen.getByDisplayValue("処理が止まる & ?")).toBeTruthy()
  expect(screen.getByText("送付内容を確認")).toBeTruthy()
  expect(api.open).not.toHaveBeenCalled()
})
