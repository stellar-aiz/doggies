// @vitest-environment jsdom
// #1410 / #1466: プロジェクトツリーから開く全画面プレビューが本文を読み、編集・保存できること。
// #1919: 本文の所有者が useProjectFile になったので、relPath（主体）が変わったら表示も保存先も
// 追随する。旧実装は自前の content state を effect で埋めるだけで、ダイアログを条件マウント
// している呼び出し側（project-tree.tsx）の事情に守られて偶然無害だった。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { useState } from "react"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"

vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

const { readProjectFileMock, writeProjectFileMock, appLogMock } = vi.hoisted(() => ({
  readProjectFileMock: vi.fn(),
  writeProjectFileMock: vi.fn(),
  appLogMock: vi.fn<(message: string) => Promise<void>>(async () => {}),
}))
vi.mock("@/lib/project-files", () => ({
  readProjectFileForEdit: readProjectFileMock,
  fileFailure: (e: unknown) => ({ kind: "test", message: e instanceof Error ? e.message : String(e) }),
  writeProjectFile: writeProjectFileMock,
}))
const { diagnosticMock } = vi.hoisted(() => ({ diagnosticMock: vi.fn() }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: appLogMock, recordAppDiagnostic: diagnosticMock }))

import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"

afterEach(async () => {
  cleanup()
  // 消滅の記録は 1 tick 遅れて走る（本体のコメント参照）。ここで流し切らないと、前のテストの
  // アンマウントが次のテストの applog に混ざる。
  await new Promise((resolve) => setTimeout(resolve, 0))
  vi.clearAllMocks()
})

const noop = () => {}

/** applog へ渡された行だけを取り出す。 */
const appLogLines = () => appLogMock.mock.calls.map(([message]) => message)

/** 未保存の下書きを作り、× で破棄の確認を出す。 */
async function openDiscardConfirm() {
  readProjectFileMock.mockResolvedValue({ status: "ready", text: "# original" })
  const onOpenChange = vi.fn()
  render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="a.md" open onOpenChange={onOpenChange} />)
  await screen.findByText("# original")
  fireEvent.click(screen.getByRole("button", { name: "編集" }))
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "# draft" } })
  fireEvent.click(screen.getByRole("button", { name: "Close" }))
  return onOpenChange
}

function NavigationFixture() {
  const [open, setOpen] = useState(true)
  const workspace = useWorkspaceFocus()
  return <>
    <button onClick={() => void workspace.focus("/proj/b", "meeting", { kind: "minutes-correction", chatKey: "b.md" })}>別の作業へ</button>
    <span data-testid="focused-project">{workspace.projectPath ?? "none"}</span>
    {open && <MarkdownPreviewDialog projectDir="/proj/a" relPath="a.md" open onOpenChange={setOpen} />}
  </>
}

describe("MarkdownPreviewDialog（#1919 本文の所有）", () => {
  it("長いパスと読み込みエラーでも閉じるボタンを見出し内に一つだけ置く", async () => {
    readProjectFileMock.mockRejectedValue(new Error("not found"))
    const relPath = "1_Communication/Minutes/20261028_長い日本語の議事録名でも閉じるボタンと文字が重ならないことを確認する会議.md"
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath={relPath} open onOpenChange={noop} />)

    expect(await screen.findByText("ファイルを読み込めませんでした。")).toBeTruthy()
    const title = screen.getByRole("heading", { name: relPath })
    const close = screen.getByRole("button", { name: "Close" })
    expect(title.parentElement?.contains(close)).toBe(true)
    expect(screen.getAllByRole("button", { name: "Close" })).toHaveLength(1)
  })

  it("移動要求は未保存の手編集を確認し、キャンセルで現在の画面を守る", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# original" })
    render(<WorkspaceFocusProvider><NavigationFixture /></WorkspaceFocusProvider>)
    await screen.findByText("# original")
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# draft" } })
    fireEvent.click(screen.getByText("別の作業へ"))
    expect(await screen.findByText("未保存の変更を破棄しますか？")).toBeTruthy()
    expect(screen.getByTestId("focused-project").textContent).toBe("none")
    fireEvent.click(screen.getByRole("button", { name: "キャンセル" }))
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("# draft")
    expect(screen.getByTestId("focused-project").textContent).toBe("none")
    await act(async () => { await Promise.resolve() })
    fireEvent.click(screen.getByText("別の作業へ"))
    fireEvent.click(await screen.findByRole("button", { name: "破棄して閉じる" }))
    await waitFor(() => expect(screen.getByTestId("focused-project").textContent).toBe("/proj/b"))
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("保存中の移動は結果を待ち、保存失敗時は編集を残す", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# original" })
    let rejectSave: (error: Error) => void = () => {}
    writeProjectFileMock.mockImplementation(() => new Promise<void>((_resolve, reject) => { rejectSave = reject }))
    render(<WorkspaceFocusProvider><NavigationFixture /></WorkspaceFocusProvider>)
    await screen.findByText("# original")
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# draft" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    fireEvent.click(screen.getByText("別の作業へ"))
    expect(screen.getByTestId("focused-project").textContent).toBe("none")
    rejectSave(new Error("permission denied"))
    expect(await screen.findByText(/保存に失敗しました: permission denied/)).toBeTruthy()
    await waitFor(() => expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("# draft"))
    expect(screen.getByTestId("focused-project").textContent).toBe("none")
  })

  it("保存中の移動は保存成功後にだけ確定する", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# original" })
    let completeSave: () => void = () => {}
    writeProjectFileMock.mockImplementation(() => new Promise<void>((resolve) => { completeSave = resolve }))
    render(<WorkspaceFocusProvider><NavigationFixture /></WorkspaceFocusProvider>)
    await screen.findByText("# original")
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# saved" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    fireEvent.click(screen.getByText("別の作業へ"))
    expect(screen.getByTestId("focused-project").textContent).toBe("none")
    await act(async () => completeSave())
    await waitFor(() => expect(screen.getByTestId("focused-project").textContent).toBe("/proj/b"))
    expect(screen.queryByRole("dialog")).toBeNull()
  })
  it("読み取り専用では本文を表示し、編集・保存を出さない", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# Plugin の本文" })
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="plugin/file.md" open onOpenChange={noop} readOnly source="files-launcher" />)
    expect(await screen.findByText("# Plugin の本文")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
    expect(appLogLines()).toContain("[md-preview] opened: plugin/file.md (source: files-launcher)")
  })

  it("未作成ファイルは空の編集欄から保存できる", async () => {
    readProjectFileMock.mockResolvedValue({ status: "missing" })
    writeProjectFileMock.mockResolvedValue(undefined)
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/stakeholders.md" open onOpenChange={noop} missingAsEmpty />)
    fireEvent.click(await screen.findByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# stakeholders" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await waitFor(() => expect(writeProjectFileMock).toHaveBeenCalledWith("/proj/a", "0_KeyContext/stakeholders.md", "# stakeholders", { status: "missing" }))
  })

  it("読込失敗は missingAsEmpty でも空の編集欄にしない", async () => {
    readProjectFileMock.mockRejectedValue({ kind: 'read', message: 'permission denied' })
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/charter.md" open onOpenChange={noop} missingAsEmpty />)
    expect(await screen.findByText("ファイルを読み込めませんでした。")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
    expect(screen.queryByRole("button", { name: "保存" })).toBeNull()
  })

  it("未保存なら閉じる操作に破棄確認を出し、キャンセルで編集を残す", async () => {
    const onOpenChange = await openDiscardConfirm()
    expect(await screen.findByText("未保存の変更を破棄しますか？")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "キャンセル" }))
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("# draft")
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
  })

  it("確認の「キャンセル」上の pointerdown を編集ダイアログの外側クリックとして扱わない（#3485）", async () => {
    // jsdom ではクリック中に再描画されないため、保留された外側クリックの判定を確認を閉じた後に起こして確かめる。
    const onOpenChange = await openDiscardConfirm()
    expect(await screen.findByText("未保存の変更を破棄しますか？")).toBeTruthy()
    // Radix は pointerdown の監視を 1 tick 遅れて始める。
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
    const cancel = screen.getByRole("button", { name: "キャンセル" })
    fireEvent.pointerDown(cancel, { button: 0 })
    fireEvent.keyDown(cancel, { key: "Escape" })
    await waitFor(() => expect(screen.queryByText("未保存の変更を破棄しますか？")).toBeNull())
    fireEvent.click(document.body)
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
    expect(screen.queryByText("未保存の変更を破棄しますか？")).toBeNull()
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("# draft")
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
  })

  it("確認を Escape で取り消すと確認だけが閉じ、下書きが残る", async () => {
    const onOpenChange = await openDiscardConfirm()
    fireEvent.keyDown(await screen.findByRole("button", { name: "キャンセル" }), { key: "Escape" })
    await waitFor(() => expect(screen.queryByText("未保存の変更を破棄しますか？")).toBeNull())
    expect(screen.getByRole("dialog")).toBeTruthy()
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("# draft")
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
  })

  it("確認から「破棄して閉じる」を押すと閉じ、closed by user が残る", async () => {
    const onOpenChange = await openDiscardConfirm()
    fireEvent.click(await screen.findByRole("button", { name: "破棄して閉じる" }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() => expect(appLogLines()).toContain("[md-preview] closed by user: a.md"))
  })

  it("保存中は閉じず、失敗後も下書きを保持する", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# original" })
    let rejectWrite: (error: Error) => void = () => {}
    writeProjectFileMock.mockImplementation(() => new Promise<void>((_resolve, reject) => { rejectWrite = reject }))
    const onOpenChange = vi.fn()
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="a.md" open onOpenChange={onOpenChange} />)
    await screen.findByText("# original")
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# draft" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
    rejectWrite(new Error("permission denied"))
    expect(await screen.findByText(/保存に失敗しました: permission denied/)).toBeTruthy()
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("# draft")
  })

  it("relPath の本文を読んで開いた状態で描き、編集 → 保存で同じパスへ書く", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 要件定義書" })
    writeProjectFileMock.mockResolvedValue(undefined)

    render(
      <MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/charter.md" open onOpenChange={noop} />
    )

    expect(await screen.findByText("# 要件定義書")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# 修正後" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))

    await waitFor(() =>
      expect(writeProjectFileMock).toHaveBeenCalledWith("/proj/a", "0_KeyContext/charter.md", "# 修正後", { status: "ready", text: "# 要件定義書" })
    )
  })

  it("空ファイルの注記はカードの外に出す（編集 → 保存で文言を書き込まない）", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "" })

    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/charter.md" open onOpenChange={noop} />)

    expect(await screen.findByText("（内容がありません）")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("")
  })

  it("主体（relPath）が変わったら前のファイルの本文を新しいパスへ書かない", async () => {
    readProjectFileMock.mockImplementation(async (_dir: string, rel: string) =>
      ({ status: "ready", text: rel.endsWith("charter.md") ? "# charter の本文" : "# stakeholders の本文" })
    )
    writeProjectFileMock.mockResolvedValue(undefined)

    const { rerender } = render(
      <MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/charter.md" open onOpenChange={noop} />
    )
    expect(await screen.findByText("# charter の本文")).toBeTruthy()

    // 保存せずに編集したまま別ファイルへ切り替える（#1918 の壊れ方の再現形）。
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# charter の編集途中" } })
    rerender(
      <MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/stakeholders.md" open onOpenChange={noop} />
    )

    expect(await screen.findByText("# stakeholders の本文")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await waitFor(() =>
      expect(writeProjectFileMock).toHaveBeenCalledWith(
        "/proj/a",
        "0_KeyContext/stakeholders.md",
        "# stakeholders の本文",
        { status: "ready", text: "# stakeholders の本文" }
      )
    )
    expect(writeProjectFileMock).not.toHaveBeenCalledWith(
      "/proj/a",
      "0_KeyContext/stakeholders.md",
      "# charter の編集途中",
      { status: "ready", text: "# stakeholders の本文" }
    )
  })
})


// #3106: 議事録の修正チャットは本文の横に並べる。横の欄が無い呼び出し元は従来の 1 列のまま。
describe("MarkdownPreviewDialog（#3106 横の欄）", () => {
  afterEach(() => window.localStorage.clear())
  const separator = () => screen.getByRole("separator", { name: "本文と横の欄の境目" })

  it("aside を渡すと本文と別のスクロール領域として横に並び、高さを固定する", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 議事録" })
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="m.md" open onOpenChange={noop} source="test" aside={<p>チャット欄</p>} />)

    const body = await screen.findByText("# 議事録")
    const aside = screen.getByText("チャット欄").closest("aside")!
    expect(aside.contains(body)).toBe(false)
    expect(aside.id).toBe("md-preview-aside-test")
    expect(aside.style.getPropertyValue("--aside-width")).toBe("400px")
    expect(separator().getAttribute("aria-controls")).toBe(aside.id)
    expect(screen.getByRole("dialog").className).toContain("h-[88vh]")
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "pane_layout", pane_id: "md-preview-aside", pane_action: "restore", width: 400 })
  })

  it("aside を渡さなければ従来の 1 列で、境目も横の欄も出さない", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 要件定義書" })
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="r.md" open onOpenChange={noop} footer={<p>操作</p>} />)

    await screen.findByText("# 要件定義書")
    expect(screen.queryByRole("separator")).toBeNull()
    expect(screen.getByRole("dialog").querySelector("aside")).toBeNull()
    expect(screen.getByRole("dialog").className).toContain("max-h-[88vh]")
    expect(diagnosticMock).not.toHaveBeenCalled()
  })

  it("保存した幅で開き、キーボードで変えた幅を保存する。壊れた保存値は初期幅に戻す", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 議事録" })
    window.localStorage.setItem("doggies.md-preview-aside.v1", JSON.stringify({ version: 1, width: 520 }))
    const { unmount } = render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="m.md" open onOpenChange={noop} aside={<p>チャット欄</p>} />)
    await screen.findByText("# 議事録")
    expect(separator().getAttribute("aria-valuenow")).toBe("520")

    // 欄は境目の右にあるので、← で広がる。jsdom では列の幅が 0 なので上限は最小幅に落ちる。
    fireEvent.keyDown(separator(), { key: "Enter" })
    expect(separator().getAttribute("aria-valuenow")).toBe("400")
    expect(JSON.parse(window.localStorage.getItem("doggies.md-preview-aside.v1")!)).toEqual({ version: 1, width: 400 })
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "pane_layout", pane_id: "md-preview-aside", pane_action: "reset", width: 400 })
    unmount()

    window.localStorage.setItem("doggies.md-preview-aside.v1", "{broken")
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="m.md" open onOpenChange={noop} aside={<p>チャット欄</p>} />)
    await screen.findByText("# 議事録")
    expect(separator().getAttribute("aria-valuenow")).toBe("400")
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "pane_layout", pane_id: "md-preview-aside", pane_action: "restore_invalid", width: 400 })
  })

  it("ドラッグ中の Escape は幅を戻すだけで、ダイアログの Escape には届かない", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 議事録" })
    const onEscapeKeyDown = vi.fn()
    const onOpenChange = vi.fn()
    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="m.md" open onOpenChange={onOpenChange} onEscapeKeyDown={onEscapeKeyDown} aside={<p>チャット欄</p>} />)
    await screen.findByText("# 議事録")
    const handle = separator()
    handle.setPointerCapture = vi.fn()
    handle.hasPointerCapture = vi.fn(() => true)
    handle.releasePointerCapture = vi.fn()

    fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 500 })
    fireEvent.keyDown(handle, { key: "Escape" })

    expect(onEscapeKeyDown).not.toHaveBeenCalled()
    expect(onOpenChange).not.toHaveBeenCalled()
    expect(handle.getAttribute("aria-valuenow")).toBe("400")
    expect(diagnosticMock).toHaveBeenCalledWith({ event: "pane_layout", pane_id: "md-preview-aside", pane_action: "cancel", width: 400 })
  })
})

// #2027: プレビューが無言で消えたのに applog には開いたことすら残っておらず、doctor は
// ログだけでは「閉じた」とすら言えなかった。終了を 1 語彙に丸めず、ユーザーの操作による
// 終了と、アンマウントによる消滅（= #2027 型の不具合の徴候）を書き分ける。
describe("#2027: 表示・終了が applog に残り、終了の理由が区別できる", () => {
  it("表示すると opened が残る", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 要件定義書" })

    render(<MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/charter.md" open onOpenChange={noop} />)

    await waitFor(() => expect(appLogLines()).toContain("[md-preview] opened: 0_KeyContext/charter.md"))
  })

  it("ユーザーが閉じたときは closed by user が残り、消滅としては数えない", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 要件定義書" })
    const onOpenChange = vi.fn()
    const { unmount } = render(
      <MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/charter.md" open onOpenChange={onOpenChange} />
    )
    await screen.findByText("# 要件定義書")

    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    // 呼び出し側は open を false にしてダイアログをアンマウントする（両導線とも条件マウント）。
    unmount()

    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() =>
      expect(appLogLines()).toContain("[md-preview] closed by user: 0_KeyContext/charter.md")
    )
    expect(appLogLines()).not.toContain("[md-preview] dismissed by unmount: 0_KeyContext/charter.md")
  })

  it("ユーザー操作なしに消えたときは dismissed by unmount が残る", async () => {
    readProjectFileMock.mockResolvedValue({ status: "ready", text: "# 要件定義書" })
    const { unmount } = render(
      <MarkdownPreviewDialog projectDir="/proj/a" relPath="0_KeyContext/charter.md" open onOpenChange={noop} />
    )
    await screen.findByText("# 要件定義書")

    unmount()

    await waitFor(() =>
      expect(appLogLines()).toContain("[md-preview] dismissed by unmount: 0_KeyContext/charter.md")
    )
    expect(appLogLines()).not.toContain("[md-preview] closed by user: 0_KeyContext/charter.md")
  })
})
