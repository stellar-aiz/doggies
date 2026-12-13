import type { ClipboardEvent } from "react"
import { describe, expect, it, vi } from "vitest"
import { pasteAttachments } from "./chat-attachment-controls"

const png = new File([new Uint8Array(3)], "image.png", { type: "image/png" })
const pdf = new File([new Uint8Array(3)], "doc.pdf", { type: "application/pdf" })

function paste({ text = "", files = [] as File[], viaItems = false }) {
  const preventDefault = vi.fn()
  const addFiles = vi.fn()
  pasteAttachments({
    preventDefault,
    clipboardData: {
      files: viaItems ? [] : files,
      items: files.map(file => ({ kind: "file", getAsFile: () => file })),
      getData: (type: string) => type === "text/plain" ? text : "",
    },
  } as unknown as ClipboardEvent<HTMLTextAreaElement>, addFiles)
  return { preventDefault, addFiles }
}

describe("pasteAttachments", () => {
  it.each([
    ["text with an image rendering in files", { text: "売上は前年比 12% 増", files: [png] }],
    ["text with an image rendering in items", { text: "売上は前年比 12% 増", files: [png], viaItems: true }],
    ["text only", { text: "文字だけ" }],
  ])("leaves %s to the default paste", (_, input) => {
    const { preventDefault, addFiles } = paste(input)
    expect(preventDefault).not.toHaveBeenCalled()
    expect(addFiles).not.toHaveBeenCalled()
  })

  it.each([
    ["an image alone", "", png],
    ["a PDF alone", "", pdf],
    ["an image with whitespace-only text", " \n", png],
    ["a non-image file with text", "doc.pdf", pdf],
  ])("attaches %s once", (_, text, file) => {
    const { preventDefault, addFiles } = paste({ text, files: [file] })
    expect(preventDefault).toHaveBeenCalledOnce()
    expect(addFiles).toHaveBeenCalledWith([file])
  })
})
