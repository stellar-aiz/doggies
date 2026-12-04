// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { ChatAttachmentDropZone } from "./chat-attachment-drop-zone"
import { installFileDropNavigationGuard } from "@/lib/file-drop"
import { applyLanguage } from "@/lib/i18n"

afterEach(() => { cleanup(); vi.clearAllMocks() })
const controls = (addFiles = vi.fn()) => ({ entries: [], unready: false, addFiles, reject: vi.fn(), retry: vi.fn(), remove: vi.fn() })
const transfer = (files: File[] = []) => ({ types: ["Files"], files, items: [], dropEffect: "none" })

describe("ファイルのドロップ", () => {
  it("子要素への複数ファイルdropを一度だけ既存添付へ渡し、強調を消す", () => {
    applyLanguage("ja")
    const control = controls()
    render(<ChatAttachmentDropZone controls={control}><textarea aria-label="依頼" /></ChatAttachmentDropZone>)
    const input = screen.getByRole("textbox")
    const files = [new File(["a"], "資料.txt"), new File(["b"], "資料.txt")]
    const dataTransfer = transfer(files)
    fireEvent.dragEnter(input, { dataTransfer })
    expect(screen.getByRole("status")).toBeTruthy()
    fireEvent.dragOver(input, { dataTransfer })
    expect(dataTransfer.dropEffect).toBe("copy")
    fireEvent.drop(input, { dataTransfer })
    expect(control.addFiles).toHaveBeenCalledExactlyOnceWith(files)
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("フォルダが通常ファイルと混在したdropは全体を拒否して理由を残す", () => {
    const control = controls()
    render(<ChatAttachmentDropZone controls={control}><textarea /></ChatAttachmentDropZone>)
    fireEvent.drop(screen.getByRole("textbox"), { dataTransfer: {
      ...transfer([new File(["a"], "資料.txt")]),
      items: [{ kind: "file", webkitGetAsEntry: () => ({ isDirectory: true, name: "資料フォルダ" }) }],
    } })
    expect(control.addFiles).not.toHaveBeenCalled()
    expect(control.reject).toHaveBeenCalledExactlyOnceWith("資料フォルダ", expect.stringContaining("unsupported_file_type:"))
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("通常テキストのdropや添付操作のない画面は取り込まない", () => {
    const control = controls()
    const { rerender } = render(<ChatAttachmentDropZone controls={control}><textarea /></ChatAttachmentDropZone>)
    expect(fireEvent.drop(screen.getByRole("textbox"), { dataTransfer: { types: ["text/plain"], files: [], items: [] } })).toBe(true)
    rerender(<ChatAttachmentDropZone><textarea /></ChatAttachmentDropZone>)
    fireEvent.drop(screen.getByRole("textbox"), { dataTransfer: transfer([new File(["a"], "a.txt")]) })
    expect(control.addFiles).not.toHaveBeenCalled()
  })

  it.each(["dragEnd", "blur"] as const)("%sでドラッグ中表示を解除する", (event) => {
    render(<ChatAttachmentDropZone controls={controls()}><textarea /></ChatAttachmentDropZone>)
    fireEvent.dragEnter(screen.getByRole("textbox"), { dataTransfer: transfer() })
    expect(screen.getByRole("status")).toBeTruthy()
    fireEvent[event](window)
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("対象外ファイルの既定遷移だけを止め、登録解除できる", () => {
    const remove = installFileDropNavigationGuard()
    try {
      const dataTransfer = transfer()
      expect(fireEvent.drop(window, { dataTransfer })).toBe(false)
      expect(dataTransfer.dropEffect).toBe("none")
      expect(fireEvent.drop(window, { dataTransfer: { types: ["text/plain"] } })).toBe(true)
    } finally { remove() }
    expect(fireEvent.drop(window, { dataTransfer: transfer() })).toBe(true)
  })
})
