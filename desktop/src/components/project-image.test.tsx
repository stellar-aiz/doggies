// @vitest-environment jsdom
// #2962: project 内の画像を read_project_image 経由で描き、読めない・描けないときは失敗表示に倒す。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

const { readProjectImageMock, appendAppLogMock } = vi.hoisted(() => ({
  readProjectImageMock: vi.fn(),
  appendAppLogMock: vi.fn().mockResolvedValue(undefined),
}))
vi.mock("@/lib/project-files", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/project-files")>(),
  readProjectImage: readProjectImageMock,
  fileFailure: (error: { kind?: string }) => ({ kind: error?.kind ?? "unknown", message: "" }),
}))
vi.mock("@/lib/app-log", () => ({ appendAppLog: appendAppLogMock }))
vi.mock("@/components/layout", () => ({ useActiveProject: () => ({ name: "ProjA", path: "/proj/a" }) }))

import { ImagePreviewDialog, ProjectImageThumbnail, ProjectImageView } from "@/components/project-image"

const PAGE = "3_Work/t/v1/render/page_01.png"
const logs = () => appendAppLogMock.mock.calls.map(([line]) => line as string)

beforeEach(() => {
  let next = 0
  URL.createObjectURL = vi.fn(() => `blob:test/${++next}`)
  URL.revokeObjectURL = vi.fn()
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe("ProjectImageView", () => {
  it("読めた画像を Blob URL で描き、アンマウントで revoke する", async () => {
    readProjectImageMock.mockResolvedValue(new Blob(["x"], { type: "image/png" }))
    const view = render(<ProjectImageView projectDir="/proj/a" relPath={PAGE} />)

    const img = await screen.findByRole("img")
    expect(img.getAttribute("src")).toBe("blob:test/1")
    expect(readProjectImageMock).toHaveBeenCalledWith("/proj/a", PAGE)

    view.unmount()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:test/1")
  })

  it("AC-5: 読み取りに失敗したら失敗表示を出し、理由をログに残す", async () => {
    readProjectImageMock.mockRejectedValue({ kind: "too_large", message: "21000000 bytes" })
    render(<ProjectImageView projectDir="/proj/a" relPath="2_Data/uat_big.png" />)

    expect(await screen.findByText("画像を読み込めませんでした。")).toBeTruthy()
    expect(screen.queryByRole("img")).toBeNull()
    await waitFor(() => expect(logs()).toContain("[img-preview] failed: 2_Data/uat_big.png kind=too_large"))
  })

  it("読めてもデコードできなければ失敗表示に倒す", async () => {
    readProjectImageMock.mockResolvedValue(new Blob(["not an image"], { type: "image/png" }))
    render(<ProjectImageView projectDir="/proj/a" relPath={PAGE} />)

    fireEvent.error(await screen.findByRole("img"))

    expect(await screen.findByText("画像を読み込めませんでした。")).toBeTruthy()
    await waitFor(() => expect(logs()).toContain(`[img-preview] failed: ${PAGE} kind=decode`))
  })

  it("project が無ければ読みに行かず失敗表示にする", async () => {
    render(<ProjectImageView projectDir={undefined} relPath={PAGE} />)

    expect(await screen.findByText("画像を読み込めませんでした。")).toBeTruthy()
    expect(readProjectImageMock).not.toHaveBeenCalled()
  })
})

describe("ImagePreviewDialog / ProjectImageThumbnail", () => {
  it("AC-12: 開いた・ユーザーが閉じたをログに残す", async () => {
    readProjectImageMock.mockResolvedValue(new Blob(["x"], { type: "image/png" }))
    const onOpenChange = vi.fn()
    render(<ImagePreviewDialog projectDir="/proj/a" relPath={PAGE} onOpenChange={onOpenChange} />)

    expect(await screen.findByText(PAGE)).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "Close" }))

    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(logs()).toEqual(expect.arrayContaining([`[img-preview] opened: ${PAGE}`, `[img-preview] closed by user: ${PAGE}`]))
  })

  it("AC-6: サムネイルを押すと、開いているプロジェクトで画像プレビューが開く", async () => {
    readProjectImageMock.mockResolvedValue(new Blob(["x"], { type: "image/png" }))
    render(<ProjectImageThumbnail relPath={PAGE} />)

    fireEvent.click(screen.getByTitle("画像を開く"))

    expect(await screen.findByRole("dialog")).toBeTruthy()
    expect(screen.getByText(PAGE)).toBeTruthy()
    expect(readProjectImageMock).toHaveBeenCalledWith("/proj/a", PAGE)
  })
})

describe("#3308: 月・年のフォルダへ移った作業の画像", () => {
  it("書かれた場所に無ければ、名前の日付の月のフォルダから読む", async () => {
    const old = "3_Work/20261003_0900_市場調査/v1/outputs/chart.png"
    const moved = "3_Work/202610/20261003_0900_市場調査/v1/outputs/chart.png"
    readProjectImageMock.mockImplementation(async (_dir: string, path: string) => {
      if (path === moved) return new Blob(["x"], { type: "image/png" })
      throw { kind: "parent" }
    })
    render(<ProjectImageView projectDir="/proj/a" relPath={old} />)

    expect((await screen.findByRole("img")).getAttribute("src")).toBe("blob:test/1")
    expect(readProjectImageMock.mock.calls.map(([, path]) => path)).toEqual([old, moved])
  })

  it("どこにも無ければ、書かれた場所での失敗として出す", async () => {
    readProjectImageMock.mockRejectedValue({ kind: "parent" })
    render(<ProjectImageView projectDir="/proj/a" relPath="3_Work/20261003_0900_市場調査/v1/outputs/chart.png" />)

    expect(await screen.findByText("画像を読み込めませんでした。")).toBeTruthy()
    expect(readProjectImageMock).toHaveBeenCalledTimes(3)
    // 失敗の理由は書かれた場所でのもの（parent）として残る
    await waitFor(() => expect(logs().some(line => line.endsWith("kind=parent"))).toBe(true))
  })
})
