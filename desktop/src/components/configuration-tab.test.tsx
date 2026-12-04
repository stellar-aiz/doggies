// @vitest-environment jsdom
// #2094「構成」タブ。受け入れ条件 AC-1 / AC-2 / AC-3 / AC-4 / AC-5 / AC-6 / AC-7 をミラーする。
// 絞り込み・内訳の導出そのものは lib/sbom.test.ts が持ち、ここは「画面に出ているか」を見る。
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ConfigurationTab } from "./configuration-tab"
import type { DoggiesSbomDocument, DoggiesSbomRead } from "@/lib/sbom"
import type { DoggiesNoticesRead } from "@/lib/notices"

const state = vi.hoisted(() => ({
  getSbom: vi.fn(),
  exportSbom: vi.fn(),
  getNotices: vi.fn(),
  exportNotices: vi.fn(),
}))

vi.mock("@/lib/sbom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/sbom")>()),
  getSbom: state.getSbom,
  exportSbom: state.exportSbom,
}))

vi.mock("@/lib/notices", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/notices")>()),
  getNotices: state.getNotices,
  exportNotices: state.exportNotices,
}))

const DOC: DoggiesSbomDocument = {
  specVersion: "1.6",
  metadata: {
    timestamp: "2026-09-16T00:00:00Z",
    component: {
      name: "doggies-desktop",
      version: "0.12.0",
      properties: [
        { name: "doggies:commit", value: "f020f5c1" },
        { name: "doggies:build-kind", value: "slim" },
      ],
    },
    properties: [
      { name: "doggies:unresolved", value: "なし" },
      { name: "doggies:license-coverage", value: "pypi 93/93 / cargo 530/531" },
    ],
  },
  components: [
    {
      name: "requests",
      version: "2.34.2",
      scope: "required",
      licenses: [{ license: { id: "MIT" } }],
      properties: [{ name: "doggies:ecosystem", value: "pypi" }],
    },
    {
      name: "certifi",
      version: "2026.1.1",
      scope: "required",
      licenses: [{ license: { id: "MPL-2.0" } }],
      properties: [{ name: "doggies:ecosystem", value: "pypi" }],
    },
    {
      name: "vite",
      version: "7.2.4",
      scope: "excluded",
      licenses: [{ expression: "MIT OR LGPL-2.1-or-later" }],
      properties: [{ name: "doggies:ecosystem", value: "npm" }],
    },
  ],
}

const OK: DoggiesSbomRead = { status: "ok", source: "/x/sbom.cdx.json", sbom: DOC }

const NOTICES_BODY = "# Third-Party Notices\n\n| MIT | [licenses/MIT.txt](licenses/MIT.txt) | 400 |\n"

const NOTICES_OK: DoggiesNoticesRead = {
  status: "ok",
  source: "/x/THIRD_PARTY_NOTICES.md",
  notices: NOTICES_BODY,
  license_texts: ["Apache-2.0", "MIT"],
  license_texts_dir: "/x/licenses",
}

beforeEach(() => {
  vi.resetAllMocks()
  state.getSbom.mockResolvedValue(OK)
  state.exportSbom.mockResolvedValue("/tmp/sbom.cdx.json")
  state.getNotices.mockResolvedValue(NOTICES_OK)
  state.exportNotices.mockResolvedValue("/tmp/THIRD_PARTY_NOTICES.md")
})

afterEach(cleanup)

describe("構成タブ（#2094）", () => {
  it("AC-1: metadata の自己申告が読める", async () => {
    render(<ConfigurationTab />)
    expect(await screen.findByText("0.12.0")).toBeTruthy()
    expect(screen.getByText("f020f5c1")).toBeTruthy()
    expect(screen.getByText("/x/sbom.cdx.json")).toBeTruthy()
    // unresolved は「なし」でも出す（限界の自己申告を隠さない）。
    expect(screen.getByText("unresolved")).toBeTruthy()
    expect(screen.getByText("なし")).toBeTruthy()
    expect(screen.getByText("pypi 93/93 / cargo 530/531")).toBeTruthy()
  })

  it("AC-2: 起動中のビルドが fat か slim か判別できる", async () => {
    render(<ConfigurationTab />)
    expect((await screen.findByTestId("build-kind")).textContent).toBe("slim")
  })

  it("AC-3: ライセンス内訳が件数順に出て LGPL / MPL が個別に名指しされる", async () => {
    render(<ConfigurationTab />)
    const breakdown = await screen.findByTestId("license-breakdown")
    const counts = within(breakdown)
      .getAllByRole("listitem")
      .map((li) => Number(li.textContent?.trim().split(/\s/)[0]))
    expect(counts).toEqual([...counts].sort((a, b) => b - a))

    const named = within(screen.getByTestId("notable-components"))
      .getAllByRole("listitem")
      .map((li) => li.textContent ?? "")
    expect(named.some((t) => t.includes("certifi") && t.includes("MPL-2.0"))).toBe(true)
    expect(named.some((t) => t.includes("vite") && t.includes("LGPL-2.1-or-later"))).toBe(true)
    expect(named.some((t) => t.includes("requests"))).toBe(false)
  })

  it("AC-4: 一覧を scope / ecosystem で絞り込める（選択肢は実データ由来）", async () => {
    render(<ConfigurationTab />)
    await screen.findByTestId("component-count")
    // Radix Select の開閉は jsdom の pointer events に依存するため、ここでは
    // 絞り込み UI の存在だけを見る（絞り込みの結果は lib/sbom.test.ts が持つ）。
    expect(screen.getByLabelText("scope")).toBeTruthy()
    expect(screen.getByLabelText("ecosystem")).toBeTruthy()

    // 検索欄は同じ filterRows を通るので、絞り込みが件数に効くことはここで確かめる。
    expect(screen.getByTestId("component-count").textContent).toBe("3 / 3 件")
    fireEvent.change(screen.getByLabelText("名前 / ライセンスで検索"), { target: { value: "vite" } })
    await waitFor(() => expect(screen.getByTestId("component-count").textContent).toBe("1 / 3 件"))
  })

  it("#2946: 公式 PPTX スキル用の「成果物だけでは満たされない要求」と declaration-check を出さない", async () => {
    render(<ConfigurationTab />)
    await screen.findByTestId("component-count")
    expect(screen.queryByTestId("unsupplied-requirements")).toBeNull()
    expect(screen.queryByText("declaration-check")).toBeNull()
  })

  it("AC-6: 保存先を選ばせて書き出す", async () => {
    render(<ConfigurationTab />)
    fireEvent.click(await screen.findByRole("button", { name: /SBOM を保存/ }))
    await waitFor(() => expect(state.exportSbom).toHaveBeenCalledWith("/x/sbom.cdx.json", "sbom-0.12.0-slim.cdx.json"))
    expect(await screen.findByText(/保存しました: \/tmp\/sbom.cdx.json/)).toBeTruthy()
  })

  it("AC-6: 保存に失敗したら黙らずに理由を出す", async () => {
    state.exportSbom.mockRejectedValue(new Error("Permission denied"))
    render(<ConfigurationTab />)
    fireEvent.click(await screen.findByRole("button", { name: /SBOM を保存/ }))
    await waitFor(() =>
      expect(screen.getAllByRole("alert").map((e) => e.textContent).join()).toContain("Permission denied")
    )
  })

  it("AC-7: 読めないときは空白ではなく理由が出る", async () => {
    state.getSbom.mockResolvedValue({
      status: "missing",
      source: "/x/sbom.cdx.json",
      reason: "SBOM（sbom.cdx.json）が配布物に同梱されていません: /x/sbom.cdx.json",
    } satisfies DoggiesSbomRead)
    render(<ConfigurationTab />)
    expect((await screen.findByRole("alert")).textContent).toContain("同梱されていません")
    expect(screen.getByText("SBOM を表示できません")).toBeTruthy()
    // SBOM が読めなくてもタブごと落ちない（ライセンス節は別の読み口を持つ）。
    expect(screen.queryByTestId("notices-body")).toBeNull()
  })

  it("AC-7: 取得そのものが失敗したときも理由が出る", async () => {
    state.getSbom.mockRejectedValue(new Error("doggies core が起動できません"))
    render(<ConfigurationTab />)
    expect((await screen.findByRole("alert")).textContent).toContain("doggies core が起動できません")
  })

  it("AC-7(#2096): 第三者ライセンス告知の本文が画面に出る", async () => {
    render(<ConfigurationTab />)
    expect((await screen.findByTestId("notices-body")).textContent).toBe(NOTICES_BODY)
    expect(screen.getByTestId("notices-license-texts").textContent).toContain("2 件")
  })

  it("AC-7(#2096): 告知をファイルとして保存できる", async () => {
    render(<ConfigurationTab />)
    fireEvent.click(await screen.findByRole("button", { name: /ファイルとして保存/ }))
    await waitFor(() =>
      expect(state.exportNotices).toHaveBeenCalledWith("/x/THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES-0.12.0.md")
    )
    expect(await screen.findByText(/保存しました: \/tmp\/THIRD_PARTY_NOTICES.md/)).toBeTruthy()
  })

  it("AC-7(#2096): 告知が読めないときは空白ではなく理由が出る", async () => {
    state.getNotices.mockResolvedValue({
      status: "missing",
      source: "/x/THIRD_PARTY_NOTICES.md",
      reason: "第三者ライセンス告知（THIRD_PARTY_NOTICES.md）が配布物に同梱されていません",
    } satisfies DoggiesNoticesRead)
    render(<ConfigurationTab />)
    await waitFor(() =>
      expect(screen.getAllByRole("alert").map((e) => e.textContent).join()).toContain("同梱されていません")
    )
    // SBOM 側は生きているので、タブの他の節はそのまま読める。
    expect(screen.getByTestId("build-kind").textContent).toBe("slim")
  })

  it("AC-7(#2096): 告知の取得そのものが失敗したときも理由が出る", async () => {
    state.getNotices.mockRejectedValue(new Error("doggies core が起動できません"))
    render(<ConfigurationTab />)
    await waitFor(() =>
      expect(screen.getAllByRole("alert").map((e) => e.textContent).join()).toContain("doggies core が起動できません")
    )
  })
})
