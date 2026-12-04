// @vitest-environment jsdom
// CreateProjectDialog（#1863）の回帰テスト。実機（Tauri）では画面自動操作が使えないため、
// 「親フォルダ選択 + 名前欄 → 結合パス → createProject」の配線はここが検証の正典
// （docs/history/20260729_desktop-ui-uat-evidence.md）。
// - AC-2: 親フォルダと名前が揃うと「作成されるフォルダ: <親>/<名前>」を表示する
// - AC-3: 「作成」は結合済みパスで createProject を呼ぶ
// - AC-4: 名前が空 / `/` / `\` を含む間は「作成」が無効
// - AC-5: 失敗時は CLI のエラー文言（同名のフォルダが既に存在します 等）をそのまま出す
//   （#1967 以降、provider は共有 error に載せず throw するので、ダイアログが受けて表示する）
// - AC-6: 親パスと名前の結合は lib/path の joinPath（= @tauri-apps/api/path の join）経由
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

const { chooseDirectoryMock, joinPathMock, createProjectMock } = vi.hoisted(() => ({
  chooseDirectoryMock: vi.fn(),
  joinPathMock: vi.fn(),
  createProjectMock: vi.fn(),
}))

vi.mock("@/lib/dialog", () => ({ chooseDirectory: chooseDirectoryMock }))
vi.mock("@/lib/path", () => ({ joinPath: joinPathMock }))
vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({
    projects: [],
    isLoading: false,
    error: null,
    initialLoaded: true,
    refresh: vi.fn(),
    importProject: vi.fn(),
    createProject: createProjectMock,
    removeProject: vi.fn(),
    setFavorite: vi.fn(),
    relinkProject: vi.fn(),
  }),
}))

import { CreateProjectDialog } from "./create-project-dialog"

const PARENT = "/reg/parent"

beforeEach(() => {
  chooseDirectoryMock.mockResolvedValue(PARENT)
  // 実装（lib/path）と同じく OS 側へ委ねる形を模す。区切りは POSIX で十分。
  joinPathMock.mockImplementation((...parts: string[]) => Promise.resolve(parts.join("/")))
  createProjectMock.mockResolvedValue(undefined)
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

// Radix は開いている間 body に pointer-events:none を敷くため、既定チェックを外す。
const user = () => userEvent.setup({ pointerEventsCheck: 0 })

async function openDialog(onRegistered?: (path: string) => void) {
  const u = user()
  render(
    <CreateProjectDialog onRegistered={onRegistered}>
      <button>新規作成</button>
    </CreateProjectDialog>
  )
  await u.click(screen.getByText("新規作成"))
  return u
}

const createButton = () => screen.getByRole("button", { name: "作成" })
const nameInput = () => screen.getByLabelText("新規フォルダ名")

describe("CreateProjectDialog（#1863）", () => {
  it("フォルダ選択は Open ダイアログで、親フォルダと名前を別々に受け取る（AC-1）", async () => {
    const u = await openDialog()
    await u.click(screen.getByRole("button", { name: /作成先の親フォルダを選択/ }))

    await waitFor(() => expect(chooseDirectoryMock).toHaveBeenCalledTimes(1))
    expect(screen.getByText(PARENT)).toBeTruthy()
    expect(nameInput()).toBeTruthy()
  })

  it("親フォルダと名前が揃うと結果パスをプレビューする（AC-2 / AC-6）", async () => {
    const u = await openDialog()
    await u.click(screen.getByRole("button", { name: /作成先の親フォルダを選択/ }))
    await u.type(nameInput(), "sample-project")

    expect(await screen.findByText(`作成されるフォルダ: ${PARENT}/sample-project`)).toBeTruthy()
    expect(joinPathMock).toHaveBeenLastCalledWith(PARENT, "sample-project")
  })

  it("「作成」は結合済みパスで createProject を呼ぶ（AC-3）", async () => {
    const u = await openDialog()
    await u.click(screen.getByRole("button", { name: /作成先の親フォルダを選択/ }))
    await u.type(nameInput(), "sample-project")
    await waitFor(() => expect(createButton().hasAttribute("disabled")).toBe(false))

    await u.click(createButton())

    await waitFor(() =>
      expect(createProjectMock).toHaveBeenCalledWith(`${PARENT}/sample-project`, undefined, "strategy")
    )
  })

  it.each([
    ["未入力", ""],
    ["空白のみ", "   "],
    ["/ を含む", "sample/project"],
    ["\\ を含む", "sample\\project"],
  ])("名前が%sの間は「作成」が無効（AC-4）", async (_label, input) => {
    const u = await openDialog()
    await u.click(screen.getByRole("button", { name: /作成先の親フォルダを選択/ }))
    await waitFor(() => expect(screen.getByText(PARENT)).toBeTruthy())
    if (input) await u.type(nameInput(), input)

    // 有効化は非同期（結合の解決待ち）なので、待ってもなお無効であることを見る。
    await waitFor(() => expect(createButton().hasAttribute("disabled")).toBe(true))
    expect(createProjectMock).not.toHaveBeenCalled()
  })

  it("失敗時は CLI のエラー文言をそのまま表示する（AC-5）", async () => {
    const message = "同名のフォルダが既に存在します: /reg/parent/sample-project"
    createProjectMock.mockRejectedValue(new Error(message))

    const u = await openDialog()
    await u.click(screen.getByRole("button", { name: /作成先の親フォルダを選択/ }))
    await u.type(nameInput(), "sample-project")
    await waitFor(() => expect(createButton().hasAttribute("disabled")).toBe(false))
    await u.click(createButton())

    expect(await screen.findByText(message)).toBeTruthy()
  })
})

// 登録直後に「作成したプロジェクト」を呼び出し側へ渡す（#1398 AC-3）。
describe("登録の通知（#1398）", () => {
  it("作成成功で onRegistered に作成したパスを渡す", async () => {
    const onRegistered = vi.fn()
    const u = await openDialog(onRegistered)
    await u.click(screen.getByRole("button", { name: /作成先の親フォルダを選択/ }))
    await u.type(nameInput(), "sample-project")
    await waitFor(() => expect(createButton().hasAttribute("disabled")).toBe(false))

    await u.click(createButton())

    await waitFor(() => expect(onRegistered).toHaveBeenCalledWith(`${PARENT}/sample-project`))
  })

  it("作成失敗では onRegistered を呼ばない", async () => {
    createProjectMock.mockRejectedValue(new Error("作成できません"))
    const onRegistered = vi.fn()
    const u = await openDialog(onRegistered)
    await u.click(screen.getByRole("button", { name: /作成先の親フォルダを選択/ }))
    await u.type(nameInput(), "sample-project")
    await waitFor(() => expect(createButton().hasAttribute("disabled")).toBe(false))

    await u.click(createButton())

    await waitFor(() => expect(createProjectMock).toHaveBeenCalled())
    expect(onRegistered).not.toHaveBeenCalled()
  })
})
