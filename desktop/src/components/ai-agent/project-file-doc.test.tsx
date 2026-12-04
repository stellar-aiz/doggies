// @vitest-environment jsdom
// #1919: ProjectFileDoc（共通ダイアログを開く .md カード）。
// 旧移行 shim（LocalMarkdownDoc）が持っていた「編集 → 保存」「書きかけの保持」「保存失敗」の
// 挙動を引き継ぎつつ、shim には無かった「主体（projectDir / relPath）の切替に追随する」まで
// 満たすことを固定する。
import { useState } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

const { readProjectFileMock, writeProjectFileMock } = vi.hoisted(() => ({
  readProjectFileMock: vi.fn(),
  writeProjectFileMock: vi.fn(),
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    readProjectFile: readProjectFileMock,
    writeProjectFile: writeProjectFileMock,
  })
})

import { ProjectFileDoc } from "@/components/ai-agent/project-file-doc"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const DISK: Record<string, string> = {
  "a/findings.md": "# A の本文",
  "b/findings.md": "# B の本文",
}

function stubDisk() {
  readProjectFileMock.mockImplementation(async (dir: string, rel: string) => {
    const text = DISK[`${dir}/${rel}`]
    if (text === undefined) throw new Error(`No such file: ${dir}/${rel}`)
    return text
  })
  writeProjectFileMock.mockResolvedValue(undefined)
}

describe("ProjectFileDoc（#1919 本文の所有者ごしの読み書き）", () => {
  it("relPath の本文を読んで描き、編集 → 保存で同じパスへ書く", async () => {
    stubDisk()
    render(<ProjectFileDoc projectDir="a" relPath="findings.md" filename="findings.md" />)
    fireEvent.click(screen.getByRole("button", { name: "findings.md" }))

    expect(await screen.findByText("# A の本文")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# 修正後" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))

    await waitFor(() => expect(writeProjectFileMock).toHaveBeenCalledWith("a", "findings.md", "# 修正後", { status: "ready", text: "# A の本文" }))
    expect(await screen.findByText("保存しました")).toBeTruthy()
  })

  it("カードから開いたポップアップで編集中の内容を保持する", async () => {
    stubDisk()
    render(<ProjectFileDoc projectDir="a" relPath="findings.md" filename="findings.md" />)
    fireEvent.click(await screen.findByRole("button", { name: "findings.md" }))
    await screen.findByRole("button", { name: "編集" })

    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "書きかけの本文" } })
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(await screen.findByText("未保存の変更を破棄しますか？")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "キャンセル" }))

    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("書きかけの本文")
  })

  it("保存に失敗したらエラーを出す（成功したことにしない）", async () => {
    stubDisk()
    writeProjectFileMock.mockRejectedValue(new Error("permission denied"))
    render(<ProjectFileDoc projectDir="a" relPath="findings.md" filename="findings.md" />)
    fireEvent.click(await screen.findByRole("button", { name: "findings.md" }))
    await screen.findByRole("button", { name: "編集" })

    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.click(screen.getByRole("button", { name: "保存" }))

    expect(await screen.findByText(/保存に失敗しました: permission denied/)).toBeTruthy()
  })

  it("読めなければ読み込めなかったことを出す（空本文を編集させない）", async () => {
    stubDisk()
    render(<ProjectFileDoc projectDir="a" relPath="missing.md" filename="missing.md" />)
    fireEvent.click(screen.getByRole("button", { name: "missing.md" }))
    expect(await screen.findByText("ファイルを読み込めませんでした。")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
  })

  it("主体（relPath）が変わったら本文が追随し、前のファイルの本文を新しいパスへ書かない", async () => {
    stubDisk()
    function Harness() {
      const [rel, setRel] = useState("findings.md")
      return (
        <>
          <button onClick={() => setRel("../b/findings.md")}>切替</button>
          <ProjectFileDoc projectDir="a" relPath={rel} filename="findings.md" />
        </>
      )
    }
    render(<Harness />)
    fireEvent.click(screen.getByRole("button", { name: "findings.md" }))
    expect(await screen.findByText("# A の本文")).toBeTruthy()

    // A を編集したまま（保存せず）主体を切り替える。
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# A の編集途中" } })
    DISK["a/../b/findings.md"] = "# B の本文"
    fireEvent.click(screen.getByRole("button", { name: "切替", hidden: true }))

    // 書きかけごと畳まれ、B の本文になる（shim 時代はここが「# A の編集途中」のままだった）。
    expect(await screen.findByText("# B の本文")).toBeTruthy()
    expect(screen.queryByText("# A の編集途中")).toBeNull()

    // そのまま保存しても、書くのは新しい主体の本文（前のファイルの編集は持ち越さない）。
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await waitFor(() =>
      expect(writeProjectFileMock).toHaveBeenCalledWith("a", "../b/findings.md", "# B の本文", { status: "ready", text: "# B の本文" })
    )
    expect(writeProjectFileMock).not.toHaveBeenCalledWith("a", "../b/findings.md", "# A の編集途中", expect.anything())
  })
})
