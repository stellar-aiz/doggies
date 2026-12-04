// @vitest-environment jsdom
// ProjectMissingNotice（#1315）の回帰テスト。
// - AC-2: missing プロジェクトの復旧案内（登録パス + 選び直しボタン）が表示される
// - AC-3: 「フォルダを選び直す」→ ネイティブダイアログ（mock）→ relinkProject 発火 →
//   成功時に onRelinked が新パスで呼ばれる（ダイアログ自体は自動操作できないため、
//   ボタン → relink の配線はこのテストが検証の正典。desktop-ui-uat-evidence 参照）
// 外部 I/O（lib/dialog）と hooks/useProjects だけ差し替えて実レンダリングで検証する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

const { chooseDirectoryMock, relinkProjectMock, removeProjectMock } = vi.hoisted(() => ({
  chooseDirectoryMock: vi.fn(),
  relinkProjectMock: vi.fn(),
  removeProjectMock: vi.fn(),
}))

vi.mock("@/lib/dialog", () => ({
  chooseDirectory: chooseDirectoryMock,
}))

vi.mock("@/hooks/useProjects", () => ({
  useProjects: () => ({
    projects: [],
    isLoading: false,
    error: null,
    initialLoaded: true,
    refresh: vi.fn(),
    importProject: vi.fn(),
    createProject: vi.fn(),
    removeProject: removeProjectMock,
    setFavorite: vi.fn(),
    relinkProject: relinkProjectMock,
  }),
}))

import { ProjectMissingNotice } from "./project-missing-notice"

const staleProject = { name: "client_old", path: "/reg/client_old", missing: true }

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe("ProjectMissingNotice", () => {
  it("登録パスと復旧ボタンを表示する", () => {
    render(<ProjectMissingNotice project={staleProject} onRelinked={vi.fn()} />)

    expect(screen.getByText("プロジェクトのフォルダが見つかりません")).toBeTruthy()
    expect(screen.getByText(/\/reg\/client_old/)).toBeTruthy()
    expect(screen.getByRole("button", { name: /フォルダを選び直す/ })).toBeTruthy()
  })

  it("フォルダ選択 → relinkProject(旧, 新) → 成功で onRelinked(新) を呼ぶ", async () => {
    chooseDirectoryMock.mockResolvedValue("/reg/client_new")
    relinkProjectMock.mockResolvedValue(undefined)
    const onRelinked = vi.fn()
    render(<ProjectMissingNotice project={staleProject} onRelinked={onRelinked} />)

    fireEvent.click(screen.getByRole("button", { name: /フォルダを選び直す/ }))

    await waitFor(() => expect(relinkProjectMock).toHaveBeenCalledWith("/reg/client_old", "/reg/client_new"))
    await waitFor(() => expect(onRelinked).toHaveBeenCalledWith("/reg/client_new"))
  })

  it("ダイアログをキャンセルしたら relink しない", async () => {
    chooseDirectoryMock.mockResolvedValue(null)
    const onRelinked = vi.fn()
    render(<ProjectMissingNotice project={staleProject} onRelinked={onRelinked} />)

    fireEvent.click(screen.getByRole("button", { name: /フォルダを選び直す/ }))

    await waitFor(() => expect(chooseDirectoryMock).toHaveBeenCalled())
    expect(relinkProjectMock).not.toHaveBeenCalled()
    expect(onRelinked).not.toHaveBeenCalled()
  })

  // #1446: 選び直す先が無い（もう使わない）フォルダのための出口。
  it("「登録を削除する」→ 確認ダイアログ確定で removeProject を呼ぶ", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    render(<ProjectMissingNotice project={staleProject} onRelinked={vi.fn()} />)

    await user.click(screen.getByRole("button", { name: /登録を削除する/ }))
    expect(await screen.findByText(/フォルダやファイル自体は削除しません/)).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "削除" }))

    expect(removeProjectMock).toHaveBeenCalledWith("/reg/client_old")
    expect(relinkProjectMock).not.toHaveBeenCalled()
  })

  // #1967: provider は共有 error に載せず throw するので、文言はこのカードが出す。
  it("relink 失敗時は文言を出し、onRelinked を呼ばない", async () => {
    chooseDirectoryMock.mockResolvedValue("/reg/client_new")
    relinkProjectMock.mockRejectedValue(new Error("付け替え先が見つかりません"))
    const onRelinked = vi.fn()
    render(<ProjectMissingNotice project={staleProject} onRelinked={onRelinked} />)

    fireEvent.click(screen.getByRole("button", { name: /フォルダを選び直す/ }))

    await waitFor(() => expect(screen.getByText("付け替え先が見つかりません")).toBeTruthy())
    expect(onRelinked).not.toHaveBeenCalled()
  })
})
