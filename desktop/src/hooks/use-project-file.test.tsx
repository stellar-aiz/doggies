// @vitest-environment jsdom
// #1918 AC-5: 「project 配下の 1 ファイルの本文」の所有者としての不変条件。
//
// 眼目は主体（projectDir + relPath）が state に同梱されていること。従来は「呼び出し側が
// 主体の変化に気づいて reset する / key を書く」設計で、10 箇所すべてで忘れうるものだった。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, waitFor } from "@testing-library/react"

const { readProjectFileMock, writeProjectFileMock } = vi.hoisted(() => ({
  readProjectFileMock: vi.fn(async (dir: string, rel: string) => ({ status: 'ready', text: `${dir}:${rel} の本文` })),
  writeProjectFileMock: vi.fn(async () => {}),
}))
vi.mock("@/lib/project-files", () => ({
  readProjectFileForEdit: readProjectFileMock,
  fileFailure: (e: unknown) => e && typeof e === 'object' && 'message' in e
    ? e : { kind: 'test', message: String(e) },
  writeProjectFile: writeProjectFileMock,
}))

import { useProjectFile } from "@/hooks/use-project-file"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  readProjectFileMock.mockImplementation(async (dir: string, rel: string) => ({ status: 'ready', text: `${dir}:${rel} の本文` }))
  writeProjectFileMock.mockImplementation(async () => {})
})

/** hook の状態を DOM へ書き出し、操作を button で叩けるようにしたハーネス。 */
function Harness({
  projectDir,
  relPath,
  reloadKey,
}: {
  projectDir?: string
  relPath: string
  reloadKey?: unknown
}) {
  const file = useProjectFile(projectDir, relPath, reloadKey)
  return (
    <>
      <div data-testid="status">{file.status}</div>
      <div data-testid="value">{file.value}</div>
      <div data-testid="text">{file.text}</div>
      <div data-testid="draft">{file.draft ?? "(なし)"}</div>
      <div data-testid="save-state">{file.saveState.status}</div>
      <div data-testid="save-error">{file.saveState.error ?? ""}</div>
      <button onClick={() => file.onChange("編集後の本文")}>編集する</button>
      <button onClick={() => file.onSave?.()} disabled={!file.onSave}>
        保存する
      </button>
    </>
  )
}

const at = (id: string) => screen.getByTestId(id).textContent
const click = async (name: string) => {
  await act(async () => {
    screen.getByRole("button", { name }).click()
  })
}

describe("useProjectFile は主体（projectDir + relPath）を state に同梱する（#1918 AC-5）", () => {
  it("主体が変わると前のファイルの本文を持ち越さない", async () => {
    const { rerender } = render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("value")).toBe("/proj/a:0_KeyContext/charter.md の本文"))

    // 読み取りを遅らせ、切替直後（新しい本文がまだ届いていない瞬間）を観測できるようにする。
    let resolveB: (value: { status: string; text: string }) => void = () => {}
    readProjectFileMock.mockImplementationOnce(() => new Promise((res) => (resolveB = res)))
    rerender(<Harness projectDir="/proj/b" relPath="0_KeyContext/charter.md" />)

    // 前プロジェクトの本文が一瞬でも残らない（残ると、その上に書いて保存 = 越境上書きになる）。
    expect(at("value")).toBe("")
    expect(at("status")).toBe("loading")

    await act(async () => resolveB({ status: 'ready', text: "/proj/b:0_KeyContext/charter.md の本文" }))
    expect(at("value")).toBe("/proj/b:0_KeyContext/charter.md の本文")
  })

  it("relPath が変わっても持ち越さない（同じプロジェクト内の別ファイル）", async () => {
    const { rerender } = render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("value")).toBe("/proj/a:0_KeyContext/charter.md の本文"))

    rerender(<Harness projectDir="/proj/a" relPath="0_KeyContext/stakeholders.md" />)
    await waitFor(() => expect(at("value")).toBe("/proj/a:0_KeyContext/stakeholders.md の本文"))
  })

  it("主体が変わると未保存の編集も持ち越さない", async () => {
    const { rerender } = render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("status")).toBe("ready"))
    await click("編集する")
    expect(at("value")).toBe("編集後の本文")

    rerender(<Harness projectDir="/proj/b" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("value")).toBe("/proj/b:0_KeyContext/charter.md の本文"))
    expect(at("draft")).toBe("(なし)")
  })

  it("projectDir が未確定なら読まず、保存もさせない", () => {
    render(<Harness relPath="0_KeyContext/charter.md" />)

    expect(readProjectFileMock).not.toHaveBeenCalled()
    expect(at("status")).toBe("loading")
    expect((screen.getByRole("button", { name: "保存する" }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("読み取りに失敗したら error で保存できない", async () => {
    readProjectFileMock.mockRejectedValueOnce(new Error("no such file"))
    render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)

    await waitFor(() => expect(at("status")).toBe("error"))
    expect(at("value")).toBe("")
    expect((screen.getByRole("button", { name: "保存する" }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("明確に存在しないファイルだけを新規作成として扱う", async () => {
    readProjectFileMock.mockResolvedValueOnce({ status: 'missing', text: '' })
    render(<Harness projectDir="/proj/a" relPath="0_KeyContext/stakeholders.md" />)
    await waitFor(() => expect(at("status")).toBe("missing"))
    await click("編集する")
    await click("保存する")
    expect(writeProjectFileMock).toHaveBeenCalledWith("/proj/a", "0_KeyContext/stakeholders.md", "編集後の本文", { status: 'missing' })
  })
})

describe("useProjectFile の保存（#1918 AC-5）", () => {
  it("save 成功後に text が書いた内容へ同期し、draft を畳む", async () => {
    render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("status")).toBe("ready"))

    await click("編集する")
    expect(at("draft")).toBe("編集後の本文")
    await click("保存する")

    expect(writeProjectFileMock).toHaveBeenCalledWith("/proj/a", "0_KeyContext/charter.md", "編集後の本文", { status: 'ready', text: "/proj/a:0_KeyContext/charter.md の本文" })
    await waitFor(() => expect(at("save-state")).toBe("saved"))
    // 保存後は「ディスクの本文 = 画面の本文」。ここがズレていたのが #1918 の巻き戻り。
    expect(at("text")).toBe("編集後の本文")
    expect(at("value")).toBe("編集後の本文")
    expect(at("draft")).toBe("(なし)")
  })

  it("save は「いま画面に出ている本文」を、開いているプロジェクトのファイルへ書く", async () => {
    const { rerender } = render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("status")).toBe("ready"))

    rerender(<Harness projectDir="/proj/b" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("value")).toBe("/proj/b:0_KeyContext/charter.md の本文"))
    await click("編集する")
    await click("保存する")

    expect(writeProjectFileMock).toHaveBeenCalledTimes(1)
    expect(writeProjectFileMock).toHaveBeenCalledWith("/proj/b", "0_KeyContext/charter.md", "編集後の本文", { status: 'ready', text: "/proj/b:0_KeyContext/charter.md の本文" })
  })

  it("保存に失敗したら error を持ち、成功したことにしない", async () => {
    writeProjectFileMock.mockRejectedValueOnce(new Error("permission denied"))
    render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("status")).toBe("ready"))

    await click("編集する")
    await click("保存する")

    await waitFor(() => expect(at("save-state")).toBe("error"))
    expect(at("save-error")).toBe("permission denied")
    expect(at("text")).toBe("/proj/a:0_KeyContext/charter.md の本文")
  })

  it("競合拒否後も元本文と下書きを保持する", async () => {
    writeProjectFileMock.mockRejectedValueOnce({ kind: 'conflict', message: 'file changed since editing began' })
    render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" />)
    await waitFor(() => expect(at("status")).toBe("ready"))
    await click("編集する")
    await click("保存する")
    await waitFor(() => expect(at("save-state")).toBe("error"))
    expect(at("save-error")).toBe("編集中にファイルが変更されたため保存できません。下書きは残っています。")
    expect(at("text")).toBe("/proj/a:0_KeyContext/charter.md の本文")
    expect(at("draft")).toBe("編集後の本文")
  })
})

describe("useProjectFile の再読込（#1918 AC-5）", () => {
  it("reloadKey が変わると読み直し、外の更新を画面へ反映する", async () => {
    const { rerender } = render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" reloadKey={0} />)
    await waitFor(() => expect(at("value")).toBe("/proj/a:0_KeyContext/charter.md の本文"))

    readProjectFileMock.mockResolvedValueOnce({ status: 'ready', text: "犬が書き換えた本文" })
    rerender(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" reloadKey={1} />)

    await waitFor(() => expect(at("value")).toBe("犬が書き換えた本文"))
  })

  it("draft がある間は外部の再読込で画面の本文を上書きしない（書きかけを消さない）", async () => {
    const { rerender } = render(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" reloadKey={0} />)
    await waitFor(() => expect(at("status")).toBe("ready"))
    await click("編集する")

    readProjectFileMock.mockResolvedValueOnce({ status: 'ready', text: "犬が書き換えた本文" })
    rerender(<Harness projectDir="/proj/a" relPath="0_KeyContext/charter.md" reloadKey={1} />)

    // ディスクの正本（text）は追随するが、書きかけ（value）は残る。
    await waitFor(() => expect(at("text")).toBe("犬が書き換えた本文"))
    expect(at("value")).toBe("編集後の本文")
    expect(at("draft")).toBe("編集後の本文")
    await click("保存する")
    expect(writeProjectFileMock).toHaveBeenCalledWith("/proj/a", "0_KeyContext/charter.md", "編集後の本文", { status: 'ready', text: "/proj/a:0_KeyContext/charter.md の本文" })
  })
})
