// @vitest-environment jsdom
import type { ReactNode } from "react"
import { act, cleanup, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"

import { ModelBadge } from "./model-badge"

const sync = vi.hoisted(() => ({ getModels: vi.fn(), subscriber: undefined as undefined | (() => void) }))

vi.mock("@/lib/models", () => ({
  getModels: sync.getModels,
  subscribeModelsInvalidation: (subscriber: () => void) => {
    sync.subscriber = subscriber
    return () => { sync.subscriber = undefined }
  },
}))
vi.mock("@/lib/repoRoot", () => ({ REPO_ROOT: "/repo" }))
vi.mock("@/components/ui/popover", () => ({
  Popover: ({ children }: { children: ReactNode }) => <>{children}</>,
  PopoverTrigger: ({ children }: { children: ReactNode }) => <>{children}</>,
  PopoverContent: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  PopoverHeader: ({ children }: { children: ReactNode }) => <>{children}</>,
  PopoverTitle: ({ children }: { children: ReactNode }) => <h2>{children}</h2>,
}))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  sync.subscriber = undefined
})

describe("ModelBadge", () => {
  it("シェパードの stage 別モデルを frontmatter の実値だけで表示する", async () => {
    sync.getModels.mockResolvedValue([
      { dog: "shepherd", stage: "pre-meeting", backend: "claude", model: "opus", source: "frontmatter" },
      { dog: "shepherd", stage: "in-meeting", backend: "claude", model: "sonnet", source: "frontmatter" },
      { dog: "shepherd", stage: "post-meeting", backend: "claude", model: "opus", source: "frontmatter" },
    ])

    render(<ModelBadge agent="meeting" />)

    const summary = await screen.findByText("Opus ほか")
    expect(summary.getAttribute("data-variant")).toBe("secondary")
    expect(screen.getByRole("button", { name: "使用モデルの内訳を表示" })).toBeTruthy()
    expect(await screen.findByText("pre-meeting")).toBeTruthy()
    expect(screen.getByText("in-meeting")).toBeTruthy()
    expect(screen.getByText("post-meeting")).toBeTruthy()
    expect(screen.getAllByText("Opus")).toHaveLength(2)
    expect(screen.getByText("Sonnet")).toBeTruthy()
    expect(screen.queryByText(/設定値|既定モデル/)).toBeNull()
  })

  it("invalidation 後に再取得し、切替前 request の後着を捨てる", async () => {
    let resolveOld!: (value: never[]) => void
    const old = new Promise<never[]>((resolve) => { resolveOld = resolve })
    sync.getModels
      .mockReturnValueOnce(old)
      .mockResolvedValueOnce([
        { dog: "shepherd", stage: "pre-meeting", backend: "codex", model: "gpt-5", source: "frontmatter" },
      ])
    render(<ModelBadge agent="meeting" />)

    await act(async () => sync.subscriber?.())
    expect(await screen.findAllByText("Gpt-5")).toHaveLength(2)
    await act(async () => resolveOld([]))
    expect(screen.getAllByText("Gpt-5")).toHaveLength(2)
    expect(sync.getModels).toHaveBeenCalledTimes(2)
  })
})
