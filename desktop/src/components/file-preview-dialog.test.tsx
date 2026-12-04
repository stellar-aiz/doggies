// @vitest-environment jsdom
// #3140: ファイルをクリックしたら、どの種類でも共通の画面を開く。中身の欄とボタンは種類ごとの動きの表に従う。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

const { readPreviewMock, openFileMock, revealMock, appendAppLogMock, readImageMock } = vi.hoisted(() => ({
  readPreviewMock: vi.fn(),
  openFileMock: vi.fn(),
  revealMock: vi.fn(),
  appendAppLogMock: vi.fn().mockResolvedValue(undefined),
  readImageMock: vi.fn(),
}))
vi.mock("@/lib/project-files", async (importOriginal) => {
  const { withEditRead } = await import("@/test/project-file-mock")
  // tryWorkPlaces（#3308）など、Tauri を呼ばない部品は本物を使う。
  return withEditRead({
    ...await importOriginal<typeof import("@/lib/project-files")>(),
    readProjectFile: vi.fn().mockResolvedValue("# notes"),
    writeProjectFile: vi.fn(),
    readProjectPreview: readPreviewMock,
    readProjectImage: readImageMock,
    openProjectFile: openFileMock,
    fileFailure: (error: { kind?: string }) => ({ kind: error?.kind ?? "unknown", message: "" }),
  })
})
vi.mock("@/lib/reveal", () => ({ openInFileManager: revealMock }))
// PDF は native の無害化のレイヤー（read_project_pdf）を通って読む（#3337）。見せ方の 1 行の JSON と PDF のバイト列を返す。
const { invokeMock } = vi.hoisted(() => ({ invokeMock: vi.fn() }))
vi.mock("@tauri-apps/api/core", () => ({ invoke: invokeMock }))
function pdfResponse(view: object, body = "%PDF-1.7"): ArrayBuffer {
  return new TextEncoder().encode(`${JSON.stringify(view)}\n${body}`).buffer
}
// Rust 側 navigation_guard が送る `navigation-blocked` を、テストから発火できるようにする。
const { navigationHandlers } = vi.hoisted(() => ({ navigationHandlers: [] as Array<() => void> }))
vi.mock("@tauri-apps/api/event", () => ({
  listen: (event: string, handler: () => void) => {
    if (event === "navigation-blocked") navigationHandlers.push(handler)
    return Promise.resolve(() => {
      const i = navigationHandlers.indexOf(handler)
      if (i >= 0) navigationHandlers.splice(i, 1)
    })
  },
}))
vi.mock("@/lib/path", () => ({ joinPath: (...parts: string[]) => Promise.resolve(parts.join("/")) }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: appendAppLogMock, recordAppDiagnostic: vi.fn() }))
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

import { FilePreviewDialog } from "@/components/file-preview-dialog"
import { ImagePreviewDialog } from "@/components/project-image"

const DIR = "/abs/proj"
const expectLogged = (message: string) => waitFor(() => expect(appendAppLogMock).toHaveBeenCalledWith(message))
const encode = (text: string) => new TextEncoder().encode(text).buffer

beforeEach(() => {
  let next = 0
  URL.createObjectURL = vi.fn(() => `blob:test/${++next}`)
  URL.revokeObjectURL = vi.fn()
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

function open(relPath: string) {
  return render(<FilePreviewDialog projectDir={DIR} relPath={relPath} onOpenChange={() => {}} from="tree" />)
}

describe("共通の画面の上部（AC-1）", () => {
  it.each([
    ["3_Work/v1/notes.md", true],
    ["3_Work/v1/chart.png", true],
    ["3_Work/v1/memo.txt", true],
    ["3_Work/v1/draw.py", false],
    ["3_Work/v1/diagram.html", true],
    ["3_Work/v1/minutes.pdf", true],
    ["3_Work/v1/deck.pptx", true],
    ["3_Work/v1/book.xlsx", true],
  ])("%s: 見出しは相対パス、「フォルダを開く」は常に、「既定のアプリで開く」は表のとおり", async (relPath, openWithApp) => {
    readPreviewMock.mockResolvedValue(encode("x"))
    invokeMock.mockResolvedValue(pdfResponse({ view: "as_is" }))
    readImageMock.mockResolvedValue(new Blob(["x"], { type: "image/png" }))
    open(relPath)

    expect(await screen.findByRole("heading", { name: relPath })).toBeTruthy()
    expect(screen.getByRole("button", { name: "フォルダを開く" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "既定のアプリで開く" }) !== null).toBe(openWithApp)
  })

  it.each(["3_Work/v1/deck.pptx", "3_Work/v1/notes.md", "3_Work/v1/chart.png"])(
    "%s: 開いた直後のフォーカスはボタンではなく画面に当たる（Enter でアプリが開かない）",
    async (relPath) => {
      readImageMock.mockResolvedValue(new Blob(["x"], { type: "image/png" }))
      open(relPath)

      const dialog = await screen.findByRole("dialog")
      await waitFor(() => expect(document.activeElement).toBe(dialog))
      expect(openFileMock).not.toHaveBeenCalled()
    },
  )

  it("「既定のアプリで開く」は相対パスで openProjectFile を呼び、記録する", async () => {
    openFileMock.mockResolvedValue(undefined)
    open("3_Work/v1/deck.pptx")

    fireEvent.click(await screen.findByRole("button", { name: "既定のアプリで開く" }))

    await waitFor(() => expect(openFileMock).toHaveBeenCalledWith(DIR, "3_Work/v1/deck.pptx"))
    await expectLogged("[file-open] opened: 3_Work/v1/deck.pptx (from: tree)")
  })

  it("開けなかったら理由を画面に出し、記録する（AC-6）", async () => {
    openFileMock.mockRejectedValue({ kind: "open", message: "no app" })
    open("3_Work/v1/deck.pptx")

    fireEvent.click(await screen.findByRole("button", { name: "既定のアプリで開く" }))

    expect((await screen.findByRole("alert")).textContent).toBe("このファイルを開けるアプリが見つからないか、開けませんでした。")
    await expectLogged("[file-open] failed: 3_Work/v1/deck.pptx (from: tree) kind=open")
  })

  it("断られたら rejected として記録する（AC-8）", async () => {
    openFileMock.mockRejectedValue({ kind: "path", message: "escape" })
    open("3_Work/v1/deck.pptx")

    fireEvent.click(await screen.findByRole("button", { name: "既定のアプリで開く" }))

    expect((await screen.findByRole("alert")).textContent).toBe("プロジェクトの外のファイルは開けません。")
    await expectLogged("[file-open] rejected: 3_Work/v1/deck.pptx (from: tree) kind=path")
  })

  it("「フォルダを開く」はファイルの絶対パスで Explorer / Finder を開く（AC-7）", async () => {
    revealMock.mockResolvedValue(undefined)
    open("3_Work/v1/deck.pptx")

    fireEvent.click(await screen.findByRole("button", { name: "フォルダを開く" }))

    await waitFor(() => expect(revealMock).toHaveBeenCalledWith("/abs/proj/3_Work/v1/deck.pptx"))
  })
})

describe("中身の欄", () => {
  it("HTML・PowerPoint・Excel は案内だけを出し、中身を読まない", async () => {
    open("3_Work/v1/diagram.html")

    expect(await screen.findByText(/アプリの中では表示しません/)).toBeTruthy()
    expect(readPreviewMock).not.toHaveBeenCalled()
    await expectLogged("[file-preview] opened: 3_Work/v1/diagram.html view=notice (from: tree)")
  })

  it("UTF-8 のテキストを表示する（AC-5）", async () => {
    readPreviewMock.mockResolvedValue(encode("一行目\n二行目"))
    open("3_Work/v1/memo.txt")

    expect((await screen.findByText(/一行目/)).textContent).toBe("一行目\n二行目")
    expect(readPreviewMock).toHaveBeenCalledWith(DIR, "3_Work/v1/memo.txt")
  })

  it("UTF-8 として読めなければ Shift_JIS で表示し、その旨を出す。選び直すと UTF-8 にも戻せる（AC-5）", async () => {
    readPreviewMock.mockResolvedValue(new Uint8Array([0x82, 0xa0, 0x82, 0xa2]).buffer)
    open("3_Work/v1/transcript.csv")

    expect(await screen.findByText("あい")).toBeTruthy()
    expect(screen.getByText("UTF-8 として読めなかったため、Shift_JIS で表示しています。")).toBeTruthy()
    await expectLogged("[file-preview] not utf-8, shown as shift_jis: 3_Work/v1/transcript.csv")

    fireEvent.change(screen.getByRole("combobox"), { target: { value: "utf-8" } })
    expect(await screen.findByText("この文字コードでは読めません。別の文字コードを選んでください。")).toBeTruthy()
  })

  it("大きすぎるテキストは中身を出さず、その旨とボタンだけを出す（AC-5）", async () => {
    readPreviewMock.mockRejectedValue({ kind: "too_large", message: "6000000 bytes" })
    open("3_Work/v1/big.json")

    expect(await screen.findByText("ファイルが大きすぎるため、中身を表示しません。")).toBeTruthy()
    expect(screen.getByRole("button", { name: "既定のアプリで開く" })).toBeTruthy()
    await expectLogged("[file-preview] failed: 3_Work/v1/big.json kind=too_large")
  })

  it("途中のフォルダをたどれない（プロジェクトの外を指すジャンクションなど）ときは、その旨を出す", async () => {
    readPreviewMock.mockRejectedValue({ kind: "parent", message: "junction" })
    open("3_Work/v1/外へのジャンクション/外.txt")

    expect(await screen.findByText(/途中のフォルダをたどれないため開けません/)).toBeTruthy()
  })

  it("読み込み中は「読み込んでいます…」を出す", async () => {
    invokeMock.mockReturnValue(new Promise(() => {}))
    open("3_Work/v1/minutes.pdf")

    expect(await screen.findByText("読み込んでいます…")).toBeTruthy()
  })

  it("ほかのアプリが使用中で読めないときは、その旨を出す", async () => {
    readPreviewMock.mockRejectedValue({ kind: "locked", message: "os error 32" })
    open("3_Work/v1/memo.txt")

    expect(await screen.findByText("ほかのアプリが使用中のため読めません。")).toBeTruthy()
  })

  it("PDF は型を application/pdf に固定した Blob URL を iframe に渡し、閉じたら revoke する（AC-13）", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "as_is" }))
    const view = open("3_Work/v1/minutes.pdf")

    const frame = await screen.findByTitle("3_Work/v1/minutes.pdf")
    expect(frame.tagName).toBe("IFRAME")
    expect(frame.getAttribute("src")).toBe("blob:test/1")
    const blob = vi.mocked(URL.createObjectURL).mock.calls[0][0] as Blob
    expect(blob.type).toBe("application/pdf")

    view.unmount()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:test/1")
  })

  it("PDF の中のリンクを止めたら、開けない旨と「既定のアプリで開く」を案内するモーダルを出す", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "as_is" }))
    openFileMock.mockResolvedValue(undefined)
    open("3_Work/v1/minutes.pdf")
    await screen.findByTitle("3_Work/v1/minutes.pdf")
    await waitFor(() => expect(navigationHandlers).toHaveLength(1))

    act(() => navigationHandlers[0]())

    const modal = await screen.findByRole("alertdialog")
    expect(modal.textContent).toContain("doggies の中からは、PDF の中のリンクを開けません。")
    await expectLogged("[file-preview] link blocked: 3_Work/v1/minutes.pdf")
    fireEvent.click(within(modal).getByRole("button", { name: "既定のアプリで開く" }))
    await waitFor(() => expect(openFileMock).toHaveBeenCalledWith(DIR, "3_Work/v1/minutes.pdf"))
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull())
  })

  it("PDF は無害化のレイヤーの入口（read_project_pdf）からだけ読み、テキストの読み口では読まない", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "as_is" }))
    open("3_Work/v1/minutes.pdf")

    await screen.findByTitle("3_Work/v1/minutes.pdf")
    expect(invokeMock).toHaveBeenCalledWith("read_project_pdf", expect.objectContaining({ projectDir: DIR, relPath: "3_Work/v1/minutes.pdf" }))
    expect(readPreviewMock).not.toHaveBeenCalled()
    expect(screen.queryByRole("status")).toBeNull()
    await expectLogged("[file-preview] pdf view=as_is: 3_Work/v1/minutes.pdf")
  })

  it("中身が PDF でないものは PDF ビューアに渡さず、doggies の案内を出す", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "not_pdf", reason: "no_header" }, ""))
    open("3_Work/v1/fake.pdf")

    expect((await screen.findByRole("alert")).textContent).toContain("このファイルは PDF として読めません。")
    expect(screen.queryByTitle("3_Work/v1/fake.pdf")).toBeNull()
    expect(screen.getByRole("button", { name: "フォルダを開く" })).toBeTruthy()
    await expectLogged("[file-preview] pdf view=not_pdf reason=no_header: 3_Work/v1/fake.pdf")
  })

  it("無害化した PDF は、取り除いたことと既定のアプリで元を見られることを添えて表示する", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "sanitized", found: { JavaScript: 3, Launch: 1 } }, "%PDF-sanitized"))
    openFileMock.mockResolvedValue(undefined)
    open("3_Work/v1/minutes.pdf")

    const frame = await screen.findByTitle("3_Work/v1/minutes.pdf")
    expect(frame.tagName).toBe("IFRAME")
    const banner = await screen.findByRole("status")
    // 1 行目だけを見出しにしたアコーディオン。詳しくは開くまで出さない（PDF の表示域を取りすぎない）。
    const title = within(banner).getByRole("button", { name: /この表示は元の PDF と同じではありません/ })
    expect(banner.textContent).not.toContain("取り除いたもの")
    fireEvent.click(title)
    expect(banner.textContent).toContain("取り除いたもの：スクリプト・ほかのプログラムの起動")
    fireEvent.click(within(banner).getByRole("button", { name: "元の PDF を既定のアプリで開く" }))
    await waitFor(() => expect(openFileMock).toHaveBeenCalledWith(DIR, "3_Work/v1/minutes.pdf"))
    const blob = vi.mocked(URL.createObjectURL).mock.calls[0][0] as Blob
    expect(await blob.text()).toBe("%PDF-sanitized")
    await expectLogged("[file-preview] pdf view=sanitized found=JavaScript:3,Launch:1: 3_Work/v1/minutes.pdf")
  })

  it("無害化できなかった PDF は、表示する前に確かめ、選んだときだけ元のまま表示する", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "needs_consent", reason: "unreadable", found: { JavaScript: 1 } }))
    open("3_Work/v1/minutes.pdf")

    const ask = await screen.findByRole("alertdialog")
    expect(ask.textContent).toContain("取り除けませんでした。")
    expect(screen.queryByTitle("3_Work/v1/minutes.pdf")).toBeNull()
    await expectLogged("[file-preview] pdf view=needs_consent reason=unreadable found=JavaScript:1: 3_Work/v1/minutes.pdf")

    fireEvent.click(within(ask).getByRole("button", { name: "表示する" }))

    expect((await screen.findByTitle("3_Work/v1/minutes.pdf")).tagName).toBe("IFRAME")
    expect(screen.getByRole("status").textContent).toContain("そのまま表示しています。")
    await expectLogged("[file-preview] pdf shown without sanitizing by user: 3_Work/v1/minutes.pdf")
  })

  it("無害化できなかった PDF の確かめの画面から、既定のアプリで開ける", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "needs_consent", reason: "timeout", found: {} }))
    openFileMock.mockResolvedValue(undefined)
    open("3_Work/v1/minutes.pdf")

    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "既定のアプリで開く" }))

    await waitFor(() => expect(openFileMock).toHaveBeenCalledWith(DIR, "3_Work/v1/minutes.pdf"))
    expect(screen.queryByTitle("3_Work/v1/minutes.pdf")).toBeNull()
  })

  it("PDF の画面を閉じたら、リンクを止めた知らせの購読もやめる", async () => {
    invokeMock.mockResolvedValue(pdfResponse({ view: "as_is" }))
    const view = open("3_Work/v1/minutes.pdf")
    await waitFor(() => expect(navigationHandlers).toHaveLength(1))

    view.unmount()

    expect(navigationHandlers).toHaveLength(0)
  })

  it(".md は今のプレビュー（編集できる画面）に、共通の上部を付けて出す（AC-2）", async () => {
    open("3_Work/v1/notes.md")

    expect(await screen.findByText("# notes")).toBeTruthy()
    expect(screen.getByRole("button", { name: "既定のアプリで開く" })).toBeTruthy()
  })
})

describe("チャットのサムネイルの画像プレビュー（AC-4）", () => {
  it("actions を渡さなければ、見出しと閉じるだけで、ボタンを足さない", async () => {
    readImageMock.mockResolvedValue(new Blob(["x"], { type: "image/png" }))
    render(<ImagePreviewDialog projectDir={DIR} relPath="3_Work/v1/chart.png" onOpenChange={() => {}} />)

    expect(await screen.findByRole("img")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "フォルダを開く" })).toBeNull()
    expect(screen.queryByRole("button", { name: "既定のアプリで開く" })).toBeNull()
  })
})
