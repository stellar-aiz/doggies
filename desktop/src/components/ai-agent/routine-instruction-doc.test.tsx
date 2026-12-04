// @vitest-environment jsdom
// 「この指示書で実行」の後に、実行前に定義を見せるカード。activeProject / 右ツリー選択だけ
// 差し替え、描画だけを観測する。作成の後にはこのカードを出さない（#3389）。
// #1919: カードが運ぶのはパスだけで、本文は useProjectFile が読む。
import { useState } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: "/proj/a" }),
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))

vi.mock("@/components/ai-agent/minutes-attach", () => ({
  MinutesAttach: () => <div />,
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

import { RoutineInstructionDoc } from "@/components/ai-agent/routine-instruction-doc"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe("RoutineInstructionDoc の実行前の確認（#3389 AC-4）", () => {
  it("選んだルーチンの定義を名前の見出しで見せ、インプットの確認と実行ボタンを出す", async () => {
    const path = "3_Work/Routine/monthly-summary/SKILL.md"
    readProjectFileMock.mockResolvedValue("# 月次サマリ")
    const onExecute = vi.fn()

    render(<RoutineInstructionDoc path={path} onExecute={onExecute} />)

    expect(await screen.findByText(/monthly-summary \/ SKILL.md/)).toBeTruthy()
    expect(readProjectFileMock).toHaveBeenCalledWith("/proj/a", path)
    expect(screen.getByText("インプットの確認")).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "ルーチンを実行" }))
    expect(onExecute).toHaveBeenCalledWith(path, [])
  })
})

describe("RoutineInstructionDoc の本文所有（#1919）", () => {
  it("主体（path）が変わったら前の指示書の本文を新しいパスへ書かない", async () => {
    readProjectFileMock.mockImplementation(async (_dir: string, rel: string) =>
      rel.includes("old") ? "# 旧作業の指示書" : "# 新作業の指示書"
    )
    writeProjectFileMock.mockResolvedValue(undefined)

    function Harness() {
      const [path, setPath] = useState("3_Work/Routine/old-routine/SKILL.md")
      return (
        <>
          <button onClick={() => setPath("3_Work/Routine/new-routine/SKILL.md")}>切替</button>
          <RoutineInstructionDoc path={path} />
        </>
      )
    }
    render(<Harness />)
    expect(await screen.findByRole("button", { name: /old-routine/ })).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: "切替" }))
    expect(await screen.findByRole("button", { name: /new-routine/ })).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: /new-routine/ }))
    await screen.findByRole("button", { name: "編集" })
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await waitFor(() =>
      expect(writeProjectFileMock).toHaveBeenCalledWith(
        "/proj/a",
        "3_Work/Routine/new-routine/SKILL.md",
        "# 新作業の指示書",
        { status: "ready", text: "# 新作業の指示書" }
      )
    )
    expect(writeProjectFileMock).not.toHaveBeenCalledWith(
      "/proj/a",
      "3_Work/Routine/new-routine/SKILL.md",
      "# 旧作業の指示書",
      expect.anything()
    )
  })
})
