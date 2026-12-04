// @vitest-environment jsdom
// #3621: 中央ヘッダー「名簿を取り込む」のダイアログ。名簿のフォルダを選び、束ごと・人ごとにチェックして取り込む。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

const roster = vi.hoisted(() => ({ run: vi.fn(), remembered: vi.fn(), remember: vi.fn(), recordFailure: vi.fn() }))
vi.mock("@/lib/roster", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/roster")>(),
  runRosterImport: roster.run,
  rememberedRosterDir: roster.remembered,
  rememberRosterDir: roster.remember,
  recordRosterImportFailure: roster.recordFailure,
}))
const dialog = vi.hoisted(() => ({ choose: vi.fn() }))
vi.mock("@/lib/dialog", () => ({ chooseDirectory: dialog.choose }))
vi.mock("@/components/markdown-preview-dialog", () => ({
  MarkdownPreviewDialog: ({ relPath, readOnly }: { relPath: string; readOnly?: boolean }) => <div data-testid="preview">{relPath}:{String(readOnly)}</div>,
}))

import { RosterImportDialog } from "./roster-import-dialog"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const DIR = "/portal/people"
const people = (unit: string, names: Record<string, boolean>) => {
  const [kind, name = ""] = unit.split("/")
  const list = Object.entries(names).map(([n, selected]) => ({ name: n, key: `${unit}:${n}`, selected }))
  return { unit, kind, name, description: "", selected: list.some((p) => p.selected), selected_count: list.filter((p) => p.selected).length, total: list.length, people: list }
}
const whole = (unit: string, selected: boolean) =>
  ({ unit, kind: "partners", name: unit.split("/")[1], description: "", selected, selected_count: Number(selected), total: 1, people: [] })
const view = (state: "absent" | "same" | "differs", bundles: unknown[], extra: object = {}) =>
  ({ project: "/p", roster_dir: DIR, team_file: "0_KeyContext/team.md", state, result: "dry_run", bundles, missing: [], ...extra })

const open = async () => {
  const u = userEvent.setup({ pointerEventsCheck: 0 })
  render(<RosterImportDialog projectDir="/p" projectName="案件A"><button>開く</button></RosterImportDialog>)
  await u.click(screen.getByRole("button", { name: "開く" }))
  return u
}
const box = (name: RegExp | string) => screen.getByRole("checkbox", { name })

describe("RosterImportDialog（#3621）", () => {
  it("[AC-12] 初めて開くとフォルダを選ばせ、選ぶと束と人の入れ子のチェックリストを出す", async () => {
    roster.remembered.mockReturnValue(null)
    dialog.choose.mockResolvedValue(DIR)
    roster.run.mockResolvedValue(view("absent", [people("members", { "青木 一": true }), people("partners/ミナト", { "佐藤 花子": true, "鈴木 一郎": true }), whole("partners/subcontracts", true)]))
    const u = await open()
    expect(screen.getByText("まだ選ばれていません")).toBeTruthy()
    expect(roster.run).not.toHaveBeenCalled()

    await u.click(screen.getByRole("button", { name: "選ぶ…" }))
    expect(roster.remember).toHaveBeenCalledWith(DIR)
    await waitFor(() => expect(roster.run).toHaveBeenCalledWith(expect.any(String), "/p", DIR, { dryRun: true }))
    expect(await screen.findByText(DIR)).toBeTruthy()
    expect(box(/自社の名簿/).getAttribute("data-state")).toBe("checked")
    expect(box("佐藤 花子").getAttribute("data-state")).toBe("checked")
    expect(screen.getByText("2 / 2 人")).toBeTruthy()
    expect(screen.getByText("取り込むと 0_KeyContext/team.md ができ、犬が会話の最初から読みます。")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "team.md を開く" })).toBeNull()
  })

  it("[AC-12] 束を押すと配下を一括で選ぶ・外す。1 人だけ選ぶと束は「一部」になり、選んだ人を --only で取り込む", async () => {
    roster.remembered.mockReturnValue(DIR)
    roster.run.mockResolvedValueOnce(view("absent", [people("members", { "青木 一": true }), people("partners/ミナト", { "佐藤 花子": true, "鈴木 一郎": true, "高橋 五月": true })]))
    const u = await open()
    const bundle = await screen.findByRole("checkbox", { name: /ミナト/ })
    await u.click(bundle)
    expect(bundle.getAttribute("data-state")).toBe("unchecked")
    expect(screen.getByText("0 / 3 人")).toBeTruthy()
    await u.click(bundle)
    expect(box("鈴木 一郎").getAttribute("data-state")).toBe("checked")
    await u.click(box("鈴木 一郎"))
    await u.click(box("高橋 五月"))
    expect(bundle.getAttribute("data-state")).toBe("indeterminate")
    expect(screen.getByText("1 / 3 人")).toBeTruthy()

    roster.run.mockResolvedValueOnce({ ...view("absent", [people("members", { "青木 一": true }), people("partners/ミナト", { "佐藤 花子": true, "鈴木 一郎": false, "高橋 五月": false })]), result: "created" })
    await u.click(screen.getByRole("button", { name: "取り込む" }))
    await waitFor(() => expect(roster.run).toHaveBeenCalledWith(expect.any(String), "/p", DIR, { only: ["members:青木 一", "partners/ミナト:佐藤 花子"], yes: false }))
    expect(await screen.findByText("team.md を作りました。新しい会話から反映されます。")).toBeTruthy()
    expect(await screen.findByText("案件の team.md は名簿と同じです。")).toBeTruthy()
    expect((screen.getByRole("button", { name: "取り込み直す" }) as HTMLButtonElement).disabled).toBe(true)
    expect(roster.run).toHaveBeenCalledTimes(2) // 取り込んだ結果をそのまま一覧に使い、名簿を読み直さない
  })

  it("[AC-12] 名簿と違うときは「名簿と違う」と出し、確認を経てから --yes で置き換える", async () => {
    roster.remembered.mockReturnValue(DIR)
    roster.run.mockResolvedValueOnce(view("differs", [people("members", { "青木 一": true, "石川 二葉": false })], { missing: [{ unit: "members", name: "上田 三郎" }] }))
    const u = await open()
    expect(await screen.findByText("案件の team.md は名簿と違います。")).toBeTruthy()
    expect(screen.getByText(/上田 三郎（members）/)).toBeTruthy()
    expect(screen.getByText("1 / 2 人")).toBeTruthy()

    await u.click(screen.getByRole("button", { name: "取り込み直す" }))
    const confirm = await screen.findByRole("alertdialog")
    expect(within(confirm).getByText(/案件側で直した内容は消えます/)).toBeTruthy()
    expect(roster.run).toHaveBeenCalledTimes(1)

    roster.run.mockResolvedValueOnce({ ...view("differs", [people("members", { "青木 一": true, "石川 二葉": false })], { missing: [{ unit: "members", name: "上田 三郎" }] }), result: "replaced" })
    await u.click(within(confirm).getByRole("button", { name: "置き換える" }))
    await waitFor(() => expect(roster.run).toHaveBeenCalledWith(expect.any(String), "/p", DIR, { only: ["members:青木 一"], yes: true }))
    expect(await screen.findByText("team.md を置き換えました。新しい会話から反映されます。")).toBeTruthy()
    expect(screen.queryByText(/上田 三郎/)).toBeNull()
  })

  it("同じでも選択を変えれば取り込み直せる。team.md は読み取り専用で開ける", async () => {
    roster.remembered.mockReturnValue(DIR)
    roster.run.mockResolvedValueOnce(view("same", [people("members", { "青木 一": true, "石川 二葉": false })]))
    const u = await open()
    const again = await screen.findByRole("button", { name: "取り込み直す" }) as HTMLButtonElement
    expect(again.disabled).toBe(true)
    await u.click(box("石川 二葉"))
    expect(again.disabled).toBe(false)
    expect(screen.getByText("案件の team.md は名簿と違います。")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "team.md を開く" }))
    expect(screen.getByTestId("preview").textContent).toBe("0_KeyContext/team.md:true")
  })

  it("誰も選んでいなければ取り込めない。読めない束は理由を出して選べない", async () => {
    roster.remembered.mockReturnValue(DIR)
    roster.run.mockResolvedValueOnce(view("absent", [people("members", { "青木 一": true }), { ...whole("partners/壊れた束", false), error: "duplicate_heading" }]))
    const u = await open()
    expect(await screen.findByText("同じ見出しが 2 つあるため読めません")).toBeTruthy()
    expect((box(/壊れた束/) as HTMLButtonElement).disabled).toBe(true)
    await u.click(box(/自社の名簿/))
    expect(screen.getByText("取り込む人を 1 人以上選んでください。")).toBeTruthy()
    expect((screen.getByRole("button", { name: "取り込む" }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("前回のフォルダが見つからなければ理由を出し、選び直せる。CLI が結果を返さなければ記録する", async () => {
    roster.remembered.mockReturnValue(DIR)
    roster.run.mockResolvedValueOnce({ project: "/p", roster_dir: DIR, team_file: "0_KeyContext/team.md", result: "failed", reason: "roster_not_found" })
    const u = await open()
    expect(await screen.findByText("名簿が見つかりません。members.md か partners/ が入っているフォルダを選んでください。")).toBeTruthy()
    expect(screen.queryByRole("list", { name: "取り込む人" })).toBeNull()

    dialog.choose.mockResolvedValue("/other/people")
    roster.run.mockRejectedValueOnce(new Error("doggies roster import closed without a result"))
    await u.click(screen.getByRole("button", { name: "変更…" }))
    expect(await screen.findByText("名簿を取り込めませんでした（doggies roster import closed without a result）")).toBeTruthy()
    expect(roster.recordFailure).toHaveBeenCalledWith("/p", "/other/people", "doggies roster import closed without a result")
  })

  it("前回取り込んだ束がいま読めないときは理由を出し、一覧は出したままにする", async () => {
    roster.remembered.mockReturnValue(DIR)
    roster.run.mockResolvedValueOnce({ ...view("differs", [people("members", { "青木 一": true }), { ...whole("partners/ミナト", false), error: "duplicate_heading" }]), state: undefined, result: "failed", reason: "selected_bundle_unreadable" })
    await open()
    expect(await screen.findByText(/前回取り込んだ束に、いま読めないものがあります。/)).toBeTruthy()
    expect(screen.getByText("同じ見出しが 2 つあるため読めません")).toBeTruthy()
    expect(box(/自社の名簿/).getAttribute("data-state")).toBe("checked")
  })

  it("一覧を読んだ後に team.md ができていたら、置き換えの確認へ進む", async () => {
    roster.remembered.mockReturnValue(DIR)
    roster.run.mockResolvedValueOnce(view("absent", [people("members", { "青木 一": true })]))
    const u = await open()
    roster.run.mockResolvedValueOnce({ ...view("differs", []), result: "not_replaced" })
    await u.click(await screen.findByRole("button", { name: "取り込む" }))
    expect(await screen.findByRole("alertdialog")).toBeTruthy()
  })
})
