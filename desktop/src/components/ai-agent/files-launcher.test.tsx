// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

const mocks = vi.hoisted(() => ({
  read: vi.fn(), findRoutine: vi.fn(), findFiles: vi.fn(), listMinutes: vi.fn(),
  activeProject: { current: { path: "/proj/a", name: "A" } },
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => mocks.activeProject.current,
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), openTree: vi.fn() }),
}))
vi.mock("@/lib/routine-artifacts", () => ({ findRoutineCandidates: mocks.findRoutine }))
vi.mock("@/lib/launcher-files", () => ({ findLauncherFiles: mocks.findFiles, validLauncherFiles: vi.fn() }))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({ readProjectFile: mocks.read, writeProjectFile: vi.fn(), listMinutes: mocks.listMinutes })
})

import { ResponseBlockView } from "./response-blocks"

const candidates = [
  { name: "job-b", path: "3_Work/Routine/job-b/SKILL.md" },
  { name: "job-a", path: "3_Work/Routine/job-a/SKILL.md" },
]
const pluginFiles = { folder: "3_Work", filename: "INSTRUCTION.md", scope: "children" as const, selectionRequired: true }

beforeEach(() => {
  mocks.read.mockResolvedValue("# Test document")
  mocks.findRoutine.mockResolvedValue({ candidates, misnamed: [] })
  mocks.findFiles.mockResolvedValue(candidates.map((c) => c.path))
  mocks.listMinutes.mockResolvedValue([])
})
afterEach(() => { cleanup(); vi.clearAllMocks() })

describe("files launcher", () => {
  it("selects a routine without a turn and carries the request to its confirmation", async () => {
    const onAction = vi.fn(), onShow = vi.fn()
    render(<ResponseBlockView block={{ type: "files-launcher", title: "ルーチン業務の実行", prompt: "/run-routine", source: { kind: "routine" } }} onAction={onAction} onShow={onShow} />)
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "今月分だけ" } })
    fireEvent.click(await screen.findByRole("button", { name: "この指示書で実行" }))
    expect(onAction).not.toHaveBeenCalled()
    expect(onShow).toHaveBeenCalledWith({ type: "routine-instruction-doc", path: candidates[0].path, request: "今月分だけ" }, "この指示書で実行")
  })

  it("creates instructions from the same free input only when no runnable instructions exist", async () => {
    mocks.findRoutine.mockResolvedValueOnce({ candidates: [], misnamed: [] })
    const onAction = vi.fn()
    render(<ResponseBlockView block={{ type: "files-launcher", title: "ルーチン業務の実行", prompt: "/run-routine", source: { kind: "routine" } }} onAction={onAction} onShow={vi.fn()} />)
    const create = await screen.findByRole("button", { name: "指示書を作成する" })
    expect(screen.getByText(/どんな指示書を作成したいか/)).toBeTruthy()
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toBe("依頼内容を入力してください")
    expect(create.hasAttribute("disabled")).toBe(true)
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "週次報告を作る" } })
    expect(create.hasAttribute("disabled")).toBe(false)
    fireEvent.click(create)
    // 作成は完了ブロックを付けない通常のターンとして送る（#3389）。
    expect(onAction).toHaveBeenCalledWith("/make-routine 週次報告を作る")
  })

  it("has no run action when there are no routine instructions", async () => {
    mocks.findRoutine.mockResolvedValueOnce({ candidates: [], misnamed: [] })
    render(<ResponseBlockView block={{ type: "files-launcher", title: "ルーチン業務の実行", prompt: "/run-routine", source: { kind: "routine" } }} onAction={vi.fn()} onShow={vi.fn()} />)
    expect(await screen.findByText(/実行できる指示書/)).toBeTruthy()
    expect(screen.queryByRole("button", { name: "この指示書で実行" })).toBeNull()
    expect(screen.getByRole("button", { name: "指示書を作成する" })).toBeTruthy()
    expect(screen.queryByText("または")).toBeNull()
  })

  it("does not offer instruction creation alongside runnable instructions", async () => {
    render(<ResponseBlockView block={{ type: "files-launcher", title: "ルーチン業務の実行", prompt: "/run-routine", source: { kind: "routine" } }} onAction={vi.fn()} onShow={vi.fn()} />)
    expect(await screen.findByRole("button", { name: "この指示書で実行" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "指示書を作成する" })).toBeNull()
    expect(screen.queryByText("または")).toBeNull()
  })

  it("shows the routine request and sends it after confirmation with the instruction excluded from attachments", async () => {
    const onAction = vi.fn()
    const minute = "1_Communication/Minutes/meeting.md"
    mocks.listMinutes.mockResolvedValueOnce([{ name: "meeting.md", relPath: minute }])
    render(<ResponseBlockView block={{ type: "routine-instruction-doc", path: candidates[0].path, request: "今月分だけ" }} onAction={onAction} />)
    expect(await screen.findByText(/追加依頼: 今月分だけ/)).toBeTruthy()
    fireEvent.click(await screen.findByRole("button", { name: "meeting.md" }))
    fireEvent.click(await screen.findByRole("button", { name: "ルーチンを実行" }))
    expect(onAction).toHaveBeenCalledWith(
      `/run-routine ${candidates[0].path}\n追加依頼: 今月分だけ\n\n参考インプット: 対象パスに添付したファイル（議事録・データ）を踏まえてルーチンを実行してください`,
      undefined,
      { extraPaths: [minute], excludePaths: [candidates[0].path] },
    )
  })

  it("attaches only a required Plugin selection", async () => {
    const onAction = vi.fn()
    const block = { type: "files-launcher" as const, title: "Plugin", prompt: "/dd:sample 既定", source: { kind: "plugin" as const, files: pluginFiles } }
    render(<ResponseBlockView block={block} onAction={onAction} />)
    await waitFor(() => expect(screen.getByRole("button", { name: "開始する" }).hasAttribute("disabled")).toBe(false))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "追加" } })
    fireEvent.click(screen.getByRole("button", { name: candidates[1].path }))
    fireEvent.click(screen.getByRole("button", { name: "開始する" }))
    expect(onAction).toHaveBeenCalledWith("/dd:sample 既定 追加", undefined, { extraPaths: [candidates[1].path] })
  })

  it("Plugin の選択と依頼を保ち、ファイル名から読み取り専用ポップアップを開く", async () => {
    const onAction = vi.fn()
    render(<ResponseBlockView block={{ type: "files-launcher", title: "Plugin", prompt: "/dd:sample", source: { kind: "plugin", files: pluginFiles } }} onAction={onAction} />)
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "追加依頼" } })
    fireEvent.click(await screen.findByRole("button", { name: candidates[1].path }))
    await waitFor(() => expect(screen.getAllByRole("button", { name: candidates[1].path })).toHaveLength(2))
    const fileButtons = screen.getAllByRole("button", { name: candidates[1].path })
    fireEvent.click(fileButtons[1])
    expect(await screen.findByRole("dialog")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
    expect(onAction).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("追加依頼")
    expect(screen.getAllByRole("button", { name: candidates[1].path })[0].getAttribute("aria-pressed")).toBe("true")
  })

  it("does not attach a preview-only Plugin file", async () => {
    const onAction = vi.fn()
    render(<ResponseBlockView block={{ type: "files-launcher", title: "Plugin", prompt: "/dd:sample", source: { kind: "plugin", files: { ...pluginFiles, selectionRequired: false } } }} onAction={onAction} />)
    await screen.findByRole("button", { name: candidates[0].path })
    fireEvent.click(screen.getByRole("button", { name: "開始する" }))
    expect(onAction).toHaveBeenCalledWith("/dd:sample", undefined, undefined)
  })
})
