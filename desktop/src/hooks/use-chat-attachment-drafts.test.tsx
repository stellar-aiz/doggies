// @vitest-environment jsdom
import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, expect, it, vi } from "vitest"
import { useChatAttachmentDrafts } from "./use-chat-attachment-drafts"

const mocks = vi.hoisted(() => ({ importAttachment: vi.fn(), appendAppLog: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: (message: string) => mocks.appendAppLog(message) }))
vi.mock("@/lib/chat-attachments", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/chat-attachments")>(),
  importAttachment: (...args: unknown[]) => mocks.importAttachment(...args),
}))

const png = (name = "clip.png") => new File(["image"], name, { type: "image/png" })
const saved = (id: string) => ({ id, relPath: `2_Data/ChatAttachments/${id}/clip.png`, name: "clip.png", bytes: 5, mime: "image/png" })

beforeEach(() => {
  mocks.importAttachment.mockReset().mockImplementation(async (_dir: string, id: string) => saved(id))
  mocks.appendAppLog.mockReset().mockResolvedValue(undefined)
})

it("鍵ごとに取り込み、保存済みと記録する（#3357）", async () => {
  const { result } = renderHook(() => useChatAttachmentDrafts("/project", true))
  act(() => result.current.controls("a").addFiles([png()]))
  expect(result.current.controls("a").unready).toBe(true)
  await waitFor(() => expect(result.current.entries("a")[0]?.status).toBe("saved"))
  const id = result.current.entries("a")[0].id
  expect(mocks.importAttachment).toHaveBeenCalledWith("/project", id, expect.any(File), 1, 5)
  expect(result.current.entries("b")).toEqual([])
  expect(result.current.controls("a").unready).toBe(false)
  expect(mocks.appendAppLog).toHaveBeenCalledWith(`[chat_attachment] status=saved import_id=${id} bytes=5`)
})

it("無効なときは取り込まない", () => {
  const { result } = renderHook(() => useChatAttachmentDrafts("/project", false))
  act(() => result.current.controls("a").addFiles([png()]))
  expect(result.current.entries("a")).toEqual([])
  expect(mocks.importAttachment).not.toHaveBeenCalled()
})

it("入口で拒んだ項目は失敗として残し、外せる", () => {
  const { result } = renderHook(() => useChatAttachmentDrafts("/project", true))
  act(() => result.current.controls("a").addFiles([new File(["x"], "a.exe")]))
  const [entry] = result.current.entries("a")
  expect(entry.status).toBe("error")
  expect(entry.error).toBe("unsupported_file_type")
  expect(mocks.appendAppLog).toHaveBeenCalledWith("[chat_attachment] status=refused reason=unsupported_file_type")
  act(() => result.current.controls("a").remove(entry))
  expect(result.current.entries("a")).toEqual([])
  expect(mocks.appendAppLog).toHaveBeenCalledWith(`[chat_attachment] status=detached import_id=${entry.id}`)
})

it("保存に失敗したら再試行できる", async () => {
  mocks.importAttachment.mockRejectedValueOnce(new Error("write_failed: disk"))
  const { result } = renderHook(() => useChatAttachmentDrafts("/project", true))
  act(() => result.current.controls("a").addFiles([png()]))
  await waitFor(() => expect(result.current.entries("a")[0]?.status).toBe("error"))
  const entry = result.current.entries("a")[0]
  expect(mocks.appendAppLog).toHaveBeenCalledWith(`[chat_attachment] status=failed import_id=${entry.id} reason=write_failed`)
  act(() => result.current.controls("a").retry(entry))
  await waitFor(() => expect(result.current.entries("a")[0]?.status).toBe("saved"))
})

it("release は下書きを消して attached / detached を記録し、後から届いた保存結果を混ぜない", async () => {
  let finish!: (value: ReturnType<typeof saved>) => void
  mocks.importAttachment.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
  const { result } = renderHook(() => useChatAttachmentDrafts("/project", true))
  act(() => result.current.controls("a").addFiles([png()]))
  const pending = result.current.entries("a")[0]
  act(() => result.current.release("a", { attached: [{ id: "sent" }], detached: [pending] }))
  expect(result.current.entries("a")).toEqual([])
  expect(mocks.appendAppLog).toHaveBeenCalledWith("[chat_attachment] status=attached import_id=sent")
  expect(mocks.appendAppLog).toHaveBeenCalledWith(`[chat_attachment] status=detached import_id=${pending.id}`)
  await act(async () => finish(saved(pending.id)))
  expect(result.current.entries("a")).toEqual([])
})

it("discard は一致する鍵だけを記録なしで捨てる", async () => {
  const { result } = renderHook(() => useChatAttachmentDrafts("/project", true))
  act(() => { result.current.controls("p::s1::composer").addFiles([png()]); result.current.controls("p::s2::composer").addFiles([png()]) })
  await waitFor(() => expect(result.current.entries("p::s2::composer")[0]?.status).toBe("saved"))
  mocks.appendAppLog.mockClear()
  act(() => result.current.discard((key) => key.startsWith("p::s1::")))
  expect(result.current.entries("p::s1::composer")).toEqual([])
  expect(result.current.entries("p::s2::composer")).toHaveLength(1)
  expect(mocks.appendAppLog).not.toHaveBeenCalled()
})
