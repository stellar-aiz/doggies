// @vitest-environment jsdom
// プロジェクト種別の観測点（#1434）。「取得は dir ごとに 1 回」を保ちつつ、書き込み側から
// refresh で取り直させられることを固める（この無効化経路が無かったのが #1434 の原因）。
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { ProjectTypeProvider } from "./project-type-provider"
import { useProjectType, useRefreshProjectType } from "@/hooks/use-project-type"
import * as projectSettings from "@/lib/project-settings"

vi.mock("@/lib/project-settings", () => ({
  getProjectType: vi.fn(),
}))

const wrapper = ({ children }: { children: ReactNode }) => <ProjectTypeProvider>{children}</ProjectTypeProvider>

const DIR = "/reg/client_a"

// 読みと refresh を 1 つの hook にまとめて renderHook する（消費側と書き込み側が同じ
// provider を見ていることを検証する形）。
const useBoth = (dir: string | undefined) => ({
  type: useProjectType(dir),
  refresh: useRefreshProjectType(),
})

describe("ProjectTypeProvider（#1434 種別の観測点）", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("dir ごとに 1 回だけ取得し、結果を配る", async () => {
    vi.mocked(projectSettings.getProjectType).mockResolvedValue("software_dev")

    const { result, rerender } = renderHook(({ dir }) => useBoth(dir), {
      wrapper,
      initialProps: { dir: DIR },
    })

    await waitFor(() => expect(result.current.type).toBe("software_dev"))
    // 再 render しても取り直さない（毎 render で doggies を spawn しないための不変則）。
    rerender({ dir: DIR })
    expect(projectSettings.getProjectType).toHaveBeenCalledTimes(1)
  })

  it("refresh すると取り直し、新しい種別が消費側へ届く（AC-1/AC-2 の土台）", async () => {
    vi.mocked(projectSettings.getProjectType).mockResolvedValue("software_dev")

    const { result } = renderHook(() => useBoth(DIR), { wrapper })
    await waitFor(() => expect(result.current.type).toBe("software_dev"))

    // 歯車ダイアログが project.type を書き換えたあとの状況を再現する。
    vi.mocked(projectSettings.getProjectType).mockResolvedValue("strategy")
    result.current.refresh(DIR)

    await waitFor(() => expect(result.current.type).toBe("strategy"))
    expect(projectSettings.getProjectType).toHaveBeenCalledTimes(2)
  })

  it("取得失敗は null に落ちる（種別は表示の出し分けにだけ効く任意情報）", async () => {
    vi.mocked(projectSettings.getProjectType).mockRejectedValue(new Error("spawn failed"))

    const { result } = renderHook(() => useBoth(DIR), { wrapper })

    await waitFor(() => expect(projectSettings.getProjectType).toHaveBeenCalledTimes(1))
    expect(result.current.type).toBeNull()
  })

  it("dir 未選択（undefined）では取得しない", async () => {
    const { result } = renderHook(() => useBoth(undefined), { wrapper })

    expect(result.current.type).toBeNull()
    expect(projectSettings.getProjectType).not.toHaveBeenCalled()
  })
})
