// @vitest-environment jsdom
// 容量を減らすダイアログ（#3209）の 3 段の配線。CLI（groom）は lib/doberman の helper を mock する。
import { StrictMode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { applyLanguage } from "@/lib/i18n"
import type { DobermanGroomCandidate, DobermanGroomPlan, DobermanGroomProgress, DobermanGroomReport } from "@/lib/doberman"

const { planMock, applyMock } = vi.hoisted(() => ({ planMock: vi.fn(), applyMock: vi.fn() }))
vi.mock("@/lib/doberman", () => ({ runDobermanGroomPlan: planMock, runDobermanGroomApply: applyMock }))

import { DobermanFreeUpDialog } from "./doberman-free-up-dialog"

const DIR = "/project"
const candidate = (rule: number, path: string, size: number): DobermanGroomCandidate => {
  const parts = path.split("/")
  return {
    id: `r${rule}:${parts.at(-2)}:${parts.at(-1)}`, rule, path, kind: rule === 2 || rule === 4 || rule === 8 ? "directory" : "file",
    size_bytes: size, reason: "x", reason_text: "CLI の理由", loses: "CLI の失うもの",
  }
}
const ONSITE = candidate(1, ".doggies/sessions/20261109-100000/onsite.wav", 320_000)
const REMOTE = candidate(1, ".doggies/sessions/20261109-100000/remote.wav", 320_000)
const AUDIO = candidate(3, ".doggies/sessions/20261005-100000/audio.wav", 1_900_000)
const LOG = candidate(4, "husky/20260920-090000-status", 2_000)
const PLAN: DobermanGroomPlan = {
  candidates: [ONSITE, REMOTE, AUDIO, LOG], excluded: [], total_bytes: 2_542_000,
  failed_units: [], notice: "CLI の注意",
}
const REPORT: DobermanGroomReport = { deleted: [], kept: [], failed: [], freed_bytes: 0 }

beforeEach(() => {
  planMock.mockReset().mockResolvedValue(PLAN)
  applyMock.mockReset().mockResolvedValue(REPORT)
})
afterEach(() => {
  applyLanguage("ja")
  cleanup()
})

const user = () => userEvent.setup({ pointerEventsCheck: 0 })
type User = ReturnType<typeof user>

/** 閉じている規則のアコーディオン（調査中で開けないものを除く）をすべて開く（#3607 で既定は閉じている）。 */
async function expandAll(u: User) {
  const closed = screen.getAllByRole("button").filter((b) => b.getAttribute("aria-expanded") === "false" && !(b as HTMLButtonElement).disabled)
  for (const trigger of closed) await u.click(trigger)
}

async function mount(onClose = vi.fn()) {
  const u = user()
  render(<DobermanFreeUpDialog projectDir={DIR} onClose={onClose} />)
  await screen.findByRole("group", { name: "合成前の録音です（onsite.wav・remote.wav）" })
  await expandAll(u)
  return u
}
const next = () => screen.getByRole("button", { name: "削除の確認へ進む" }) as HTMLButtonElement
const pick = (item: DobermanGroomCandidate) => screen.getByLabelText(`${item.path} を削除の対象にする`)

describe("候補の段（#3209 AC-1 / AC-2 / AC-6）", () => {
  it("規則ごとに、理由・消すと失うもの・件数とサイズをまとめ、どれも選ばない", async () => {
    await mount()
    expect(planMock).toHaveBeenCalledWith({ repoRoot: expect.any(String), projectDir: DIR, onProgress: expect.any(Function) })
    const mixed = screen.getByRole("group", { name: "合成前の録音です（onsite.wav・remote.wav）" })
    expect(within(mixed).getByText("2 件・640.0 KB")).toBeTruthy()
    expect(within(mixed).getByText("消すと失うもの: 合成のやり直し（合成済みの録音が無ければ、この会議の録音そのもの。共有先からも原本が消えます）")).toBeTruthy()
    expect(within(mixed).getByText("会議 2026-11-09 10:00 · onsite.wav")).toBeTruthy()
    const audio = screen.getByRole("group", { name: "会議の録音です（合成済み・取り込んだ録音）" })
    expect(within(audio).getByText("消すと失うもの: この会議の録音（録音から議事録を作り直せなくなります。共有先からも原本が消えます）")).toBeTruthy()
    expect(within(audio).getByText("1.9 MB")).toBeTruthy()
    expect(screen.getByText("実行ログ husky · 2026-09-20 09:00")).toBeTruthy()
    // CLI の日本語（reason_text / loses / notice）は出さない。
    expect(document.body.textContent).not.toMatch(/CLI の/)
    // 実行ログに件数の保護は無い（Issue #571 AC-5）。
    expect(document.body.textContent).not.toMatch(/直近\s*20\s*件|新しい\s*20\s*件/)
    for (const box of screen.getAllByRole("checkbox")) expect(box.getAttribute("aria-checked")).toBe("false")
    expect(screen.getByText("選択: 0 件・0 B")).toBeTruthy()
    expect(next().disabled).toBe(true)
  })

  it("同じ実行名の端末ログと共有済みの旧ログを別々に選択できる", async () => {
    const legacy = candidate(8, `.doggies/logs/${LOG.path}`, 3_000)
    planMock.mockResolvedValue({ ...PLAN, candidates: [...PLAN.candidates, legacy], total_bytes: PLAN.total_bytes + 3_000 })
    const u = await mount()
    const shared = screen.getByRole("group", { name: "案件内に残る30日以上前の旧実行ログです" })
    expect(within(shared).getByText("実行ログ husky · 2026-09-20 09:00")).toBeTruthy()
    await u.click(pick(legacy))
    expect(pick(LOG).getAttribute("aria-checked")).toBe("false")
    await u.click(next())
    expect(screen.getByText("1 件（3.0 KB）を削除します。")).toBeTruthy()
    expect(screen.getByText(/共有先全員の旧実行ログ/)).toBeTruthy()
  })

  it("選んで外すと、また進めなくなる。規則ごとの「すべて選ぶ」は規則の中だけを選ぶ", async () => {
    const u = await mount()
    await u.click(pick(AUDIO))
    expect(next().disabled).toBe(false)
    await u.click(pick(AUDIO))
    expect(next().disabled).toBe(true)
    await u.click(screen.getByLabelText("合成前の録音です（onsite.wav・remote.wav）: すべて選ぶ"))
    expect(screen.getByText("選択: 2 件・640.0 KB")).toBeTruthy()
    expect(pick(AUDIO).getAttribute("aria-checked")).toBe("false")
  })

  it("候補が無ければその旨だけを出し、削除の操作を出さない", async () => {
    planMock.mockResolvedValue({ ...PLAN, candidates: [], total_bytes: 0 })
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    expect(await screen.findByText("消してよい候補は見つかりませんでした。")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "削除の確認へ進む" })).toBeNull()
    expect(screen.queryByRole("button", { name: "削除する" })).toBeNull()
    // 候補がある前提の説明文は出さない（#3258 AC-3）。
    expect(screen.queryByText(/最初は何も選ばれていません/)).toBeNull()
    expect(screen.getByRole("dialog").getAttribute("aria-describedby")).toBeNull()
  })

  it.each([
    { lang: "ja" as const, name: "会議の録音です（合成済み・取り込んだ録音）", loses: "消すと失うもの: この会議の録音（録音から議事録を作り直せなくなります。共有先からも原本が消えます）", stale: /議事録ができて|30日以上前の録音/ },
    { lang: "en" as const, name: "Meeting recordings (mixed or imported)",
      loses: /minutes can no longer be regenerated from it\)\. Originals are also removed for everyone you share with/, stale: /Minutes were written|older than 30 days/ },
  ])("Issue #567 AC-5: 録音は議事録の有無・日数によらず 1 つの見出しで、再作成できないことと共有先の原本を出す（$lang）", async ({ lang, name, loses, stale }) => {
    applyLanguage(lang)
    const recent = candidate(3, ".doggies/sessions/20261227-100000/audio.wav", 640_000)
    planMock.mockResolvedValue({ ...PLAN, candidates: [...PLAN.candidates, recent] })
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    const group = await screen.findByRole("group", { name })
    expect(within(group).getByText(loses)).toBeTruthy()
    await expandAll(user())
    expect(group.textContent).toContain(recent.path)
    expect(group.textContent).toContain(AUDIO.path)
    expect(document.body.textContent).not.toMatch(stale)
    for (const box of screen.getAllByRole("checkbox")) expect(box.getAttribute("aria-checked")).toBe("false")
  })

  it("削除が終われば onApplied を呼ぶ（#3258 AC-1）", async () => {
    const onApplied = vi.fn()
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} onApplied={onApplied} />)
    await screen.findByRole("group", { name: "合成前の録音です（onsite.wav・remote.wav）" })
    await expandAll(u)
    expect(screen.getByText(/最初は何も選ばれていません/)).toBeTruthy()
    await u.click(pick(AUDIO))
    await u.click(next())
    expect(onApplied).not.toHaveBeenCalled()
    await u.click(screen.getByRole("button", { name: "削除する" }))
    await screen.findByText("削除の結果")
    expect(onApplied).toHaveBeenCalledTimes(1)
  })

  it("StrictMode でも開いたときに CLI を 1 回だけ起動し、候補を出す。再試行も 1 回ずつ（#3455）", async () => {
    planMock.mockRejectedValueOnce(new Error("壊れた"))
    const u = user()
    render(<StrictMode><DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} /></StrictMode>)
    expect(await screen.findByText("候補を調べられませんでした: 壊れた")).toBeTruthy()
    expect(planMock).toHaveBeenCalledTimes(1)
    await u.click(screen.getByRole("button", { name: "再試行" }))
    await screen.findByRole("group", { name: "合成前の録音です（onsite.wav・remote.wav）" })
    expect(planMock).toHaveBeenCalledTimes(2)
  })
})

describe("確認と実行（#3209 AC-3 / AC-4 / AC-5）", () => {
  it("2 件選ぶと件数とサイズ、元に戻せないことと同期フォルダの注意を出し、その 2 件だけを消す", async () => {
    applyMock.mockResolvedValue({
      deleted: [{ id: ONSITE.id, rule: 1, path: ONSITE.path, size_bytes: ONSITE.size_bytes }, { id: AUDIO.id, rule: 3, path: AUDIO.path, size_bytes: AUDIO.size_bytes }],
      kept: [], failed: [], freed_bytes: 2_220_000,
    })
    const u = await mount()
    await u.click(pick(ONSITE))
    await u.click(pick(AUDIO))
    expect(screen.getByText("選択: 2 件・2.2 MB")).toBeTruthy()
    await u.click(next())

    expect(screen.getByText("2 件（2.2 MB）を削除します。")).toBeTruthy()
    expect(screen.getByText("削除は元に戻せません。")).toBeTruthy()
    expect(screen.getByText("OneDrive などの同期フォルダでは、共有している全員の手元から消えます。")).toBeTruthy()
    expect(screen.getByText(/手元に実体が無いファイルは、消しても手元の空きは増えません/)).toBeTruthy()
    expect(applyMock).not.toHaveBeenCalled()

    await u.click(screen.getByRole("button", { name: "削除する" }))
    await screen.findByText("削除の結果")
    expect(applyMock).toHaveBeenCalledWith({ repoRoot: expect.any(String), projectDir: DIR, ids: [ONSITE.id, AUDIO.id] })
    expect(screen.getByText("削除しました: 2 件（2.2 MB）")).toBeTruthy()
    expect(screen.queryByText(/^削除しなかったもの（/)).toBeNull()
  })

  it("「戻る」で選択を変えると、確認の件数とサイズが追随する", async () => {
    const u = await mount()
    await u.click(pick(AUDIO))
    await u.click(next())
    expect(screen.getByText("1 件（1.9 MB）を削除します。")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "戻る" }))
    await u.click(pick(LOG))
    await u.click(next())
    expect(screen.getByText("2 件（1.9 MB）を削除します。")).toBeTruthy()
  })

  it("条件が崩れて消さなかったものは理由つきで、消せなかったものはエラーとして出す", async () => {
    applyMock.mockResolvedValue({
      deleted: [], kept: [{ id: AUDIO.id, rule: 3, reason: "session_busy" }],
      failed: [{ id: ONSITE.id, rule: 1, path: ONSITE.path, reason: "access_denied" }], freed_bytes: 0,
    })
    const u = await mount()
    await u.click(pick(AUDIO))
    await u.click(pick(ONSITE))
    await u.click(next())
    await u.click(screen.getByRole("button", { name: "削除する" }))

    await screen.findByText("削除の結果")
    expect(screen.getByText("削除したものはありません。")).toBeTruthy()
    expect(screen.getByText("削除しなかったもの（1 件）")).toBeTruthy()
    expect(screen.getByText("その会議を処理中のため")).toBeTruthy()
    const failed = screen.getByRole("alert")
    expect(within(failed).getByText("削除できなかったもの（1 件）")).toBeTruthy()
    expect(within(failed).queryByText("PermissionError")).toBeNull()
    expect(within(failed).getByText("アクセスが拒否されたため（同期中、またはほかのアプリで使用中の可能性があります）")).toBeTruthy()
  })

  it("一部が消えなかった（CLI の終了コード 1）ときも、消したものと消さなかったものを理由つきで出す（#3256）", async () => {
    applyMock.mockResolvedValue({
      deleted: [{ id: AUDIO.id, rule: 3, path: AUDIO.path, size_bytes: AUDIO.size_bytes }],
      kept: [
        { id: ONSITE.id, rule: 1, reason: "unexpected_entry_type" },
        { id: "r3:../x:audio.wav", rule: 3, reason: "path_not_allowed" },
      ],
      failed: [], freed_bytes: AUDIO.size_bytes,
    })
    const u = await mount()
    await u.click(pick(AUDIO))
    await u.click(pick(ONSITE))
    await u.click(next())
    await u.click(screen.getByRole("button", { name: "削除する" }))

    await screen.findByText("削除の結果")
    expect(screen.getByText("削除しました: 1 件（1.9 MB）")).toBeTruthy()
    expect(screen.getByText("会議 2026-10-05 10:00 · audio.wav")).toBeTruthy()
    expect(screen.getByText("削除しなかったもの（2 件）")).toBeTruthy()
    expect(screen.getByText("ファイルとフォルダの種類が変わっていたため")).toBeTruthy()
    expect(screen.getByText("r3:../x:audio.wav")).toBeTruthy()
    expect(screen.getByText("削除してよい場所ではないため")).toBeTruthy()
    expect(screen.queryByText(/削除できませんでした/)).toBeNull()
  })

  it("実行中は閉じられず、終わるまで操作できない", async () => {
    let finish: (report: DobermanGroomReport) => void = () => {}
    applyMock.mockReturnValue(new Promise<DobermanGroomReport>((resolve) => { finish = resolve }))
    const onClose = vi.fn()
    const u = await mount(onClose)
    await u.click(pick(AUDIO))
    await u.click(next())
    await u.click(screen.getByRole("button", { name: "削除する" }))

    expect(await screen.findByText(/削除が終わるまで、この画面は閉じられません。/)).toBeTruthy()
    expect((screen.getByRole("button", { name: "削除しています…" }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole("button", { name: "戻る" }) as HTMLButtonElement).disabled).toBe(true)
    await u.keyboard("{Escape}")
    expect(onClose).not.toHaveBeenCalled()

    finish({ ...REPORT, deleted: [{ id: AUDIO.id, rule: 3, path: AUDIO.path, size_bytes: AUDIO.size_bytes }], freed_bytes: AUDIO.size_bytes })
    await screen.findByText("削除しました: 1 件（1.9 MB）")
    await u.click(screen.getAllByRole("button", { name: "閉じる" }).at(-1)!)
    expect(onClose).toHaveBeenCalled()
  })

  it("削除の CLI が結果を返さず失敗したら確認の段に留まり、調べ直すと選択を空に戻す", async () => {
    applyMock.mockRejectedValue(new Error("doggies doberman groom closed without emitting a result"))
    const u = await mount()
    await u.click(pick(AUDIO))
    await u.click(next())
    await u.click(screen.getByRole("button", { name: "削除する" }))

    expect(await screen.findByText("削除できませんでした: doggies doberman groom closed without emitting a result")).toBeTruthy()
    expect((screen.getByRole("button", { name: "削除する" }) as HTMLButtonElement).disabled).toBe(true)
    await u.click(screen.getByRole("button", { name: "候補を調べ直す" }))
    await screen.findByRole("group", { name: "合成前の録音です（onsite.wav・remote.wav）" })
    expect(planMock).toHaveBeenCalledTimes(2)
    expect(screen.getByText("選択: 0 件・0 B")).toBeTruthy()
  })
})

describe("会話用フォルダ（規則 5、#3364）", () => {
  const KEY = "sk1-" + "a".repeat(32)
  const conversation = (dog: string, key: string, size: number): DobermanGroomCandidate => ({
    id: `r5:${dog}:${key}:plain`, rule: 5, path: `doggies-toolgate-conv-${key.slice(4, 20)}`, kind: "directory",
    size_bytes: size, reason: "conversation_unused_30_days", reason_text: "CLI の理由", loses: "CLI の失うもの",
    last_used: "2026-10-01T09:30:00",
  })
  const RESTORED = conversation("husky", KEY, 14_000_000)
  const LOST = conversation("doberman", "sk1-" + "b".repeat(32), 3_000_000)

  async function mountConversations(candidates: DobermanGroomCandidate[]) {
    planMock.mockResolvedValue({ ...PLAN, candidates, total_bytes: sizeOf(candidates) })
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    const group = await screen.findByRole("group", { name: "30日以上使っていない会話の会話用フォルダです" })
    await expandAll(u)
    return { u, group }
  }
  const sizeOf = (items: DobermanGroomCandidate[]) => items.reduce((sum, item) => sum + item.size_bytes, 0)

  it("会話の種別と最後に使った日時で並べ、「消すと失うもの」は規則の見出しに 1 回だけ出す（Issue #371）", async () => {
    const { group } = await mountConversations([RESTORED, LOST])
    expect(within(group).getByText("会話 husky · 最後に使った日時 2026-10-01 09:30")).toBeTruthy()
    expect(within(group).getByText("会話 doberman · 最後に使った日時 2026-10-01 09:30")).toBeTruthy()
    expect(within(group).getAllByText("消すと失うもの: 接続先が覚えている会話の続き（続けるには、この会話から新しく始めます）")).toHaveLength(1)
    expect(document.body.textContent).not.toMatch(/undefined|CLI の|続きができなくなります/)
  })

  it("確認の段でも「消すと失うもの」を出し、消さなかった理由を会話の言葉で出す", async () => {
    applyMock.mockResolvedValue({ deleted: [], kept: [{ id: LOST.id, rule: 5, reason: "conversation_busy" }], failed: [], freed_bytes: 0 })
    const { u } = await mountConversations([RESTORED, LOST])
    await u.click(pick(LOST))
    await u.click(next())
    await expandAll(u)
    expect(screen.getByText("消すと失うもの: 接続先が覚えている会話の続き（続けるには、この会話から新しく始めます）")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "削除する" }))
    await screen.findByText("削除の結果")
    expect(screen.getByText("会話 doberman · 最後に使った日時 2026-10-01 09:30")).toBeTruthy()
    expect(screen.getByText("その会話を使っているため")).toBeTruthy()
  })

  it("削除の結果の行にも、最後に使った日時の値を出す（結果の行は id・パス・サイズしか持たない）", async () => {
    applyMock.mockResolvedValue({
      deleted: [{ id: RESTORED.id, rule: 5, path: RESTORED.path, size_bytes: RESTORED.size_bytes }],
      kept: [], failed: [], freed_bytes: RESTORED.size_bytes,
    })
    const { u } = await mountConversations([RESTORED, LOST])
    await u.click(pick(RESTORED))
    await u.click(next())
    await u.click(screen.getByRole("button", { name: "削除する" }))
    await screen.findByText("削除しました: 1 件（14.0 MB）")
    const label = screen.getByText("会話 husky · 最後に使った日時 2026-10-01 09:30")
    // 狭い幅でも日時を切らない（省略せず折り返す）。
    expect(label.className).not.toMatch(/truncate/)
  })

  it("英語表示", async () => {
    applyLanguage("en")
    planMock.mockResolvedValue({ ...PLAN, candidates: [RESTORED, LOST] })
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    const group = await screen.findByRole("group", { name: "A conversation folder unused for 30 days or more" })
    await expandAll(user())
    expect(within(group).getByText("Conversation husky · last used 2026-10-01 09:30")).toBeTruthy()
    expect(within(group).getByText("Lost if deleted: What the provider remembers of the chat (to continue, start a new chat from it)")).toBeTruthy()
    expect(document.body.textContent).not.toMatch(/[぀-ヿ]/)
  })
})

describe("英語表示（#3209 AC-7）", () => {
  it("3 段の文言が英語になる", async () => {
    applyLanguage("en")
    applyMock.mockResolvedValue({ ...REPORT, kept: [{ id: AUDIO.id, rule: 3, reason: "session_busy" }] })
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await screen.findByRole("group", { name: "Unmixed recordings (onsite.wav, remote.wav)" })
    await expandAll(u)
    expect(screen.getByText("Free up space")).toBeTruthy()
    expect(screen.getAllByText(/^Lost if deleted:/)).toHaveLength(3)
    await u.click(screen.getByLabelText(`Select ${AUDIO.path} for deletion`))
    await u.click(screen.getByRole("button", { name: "Continue to confirm" }))
    expect(screen.getByText("Deletion cannot be undone.")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "Delete" }))
    await screen.findByText("Deletion result")
    expect(screen.getByText("The meeting is being processed")).toBeTruthy()
    expect(document.body.textContent).not.toMatch(/[぀-ヿ]/)
  })
})

describe("英語表示の単数・複数（#3235）", () => {
  const reportOf = (...items: DobermanGroomCandidate[]) => ({
    deleted: items.map((c) => ({ id: c.id, rule: c.rule, path: c.path, size_bytes: c.size_bytes })),
    kept: items.map((c) => ({ id: c.id, rule: c.rule, reason: "session_busy" })),
    failed: items.map((c) => ({ id: c.id, rule: c.rule, reason: "missing" })),
    freed_bytes: items.reduce((sum, c) => sum + c.size_bytes, 0),
  }) as DobermanGroomReport

  async function run(items: DobermanGroomCandidate[]) {
    applyLanguage("en")
    planMock.mockResolvedValue({ ...PLAN, candidates: items })
    applyMock.mockResolvedValue(reportOf(...items))
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await screen.findByRole("group")
    await expandAll(u)
    return u
  }

  it("1 件のときは単数: 規則の見出し・選択・確認・結果の段", async () => {
    const u = await run([AUDIO])
    expect(screen.getByText("1 item · 1.9 MB")).toBeTruthy()
    await u.click(screen.getByLabelText(`Select ${AUDIO.path} for deletion`))
    expect(screen.getByText("Selected: 1 item · 1.9 MB")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "Continue to confirm" }))
    expect(screen.getByText("1 item (1.9 MB) will be deleted.")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "Delete" }))
    await screen.findByText("Deleted: 1 item (1.9 MB)")
    expect(screen.getByText("Not deleted (1 item)")).toBeTruthy()
    expect(screen.getByText("Could not delete (1 item)")).toBeTruthy()
    expect(document.body.textContent).not.toMatch(/1 items/)
  })

  it("2 件のときは複数", async () => {
    const u = await run([ONSITE, REMOTE])
    expect(screen.getByText("2 items · 640.0 KB")).toBeTruthy()
    await u.click(screen.getByLabelText("Unmixed recordings (onsite.wav, remote.wav): select all"))
    expect(screen.getByText("Selected: 2 items · 640.0 KB")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "Continue to confirm" }))
    expect(screen.getByText("2 items (640.0 KB) will be deleted.")).toBeTruthy()
    await u.click(screen.getByRole("button", { name: "Delete" }))
    await screen.findByText("Deleted: 2 items (640.0 KB)")
    expect(screen.getByText("Not deleted (2 items)")).toBeTruthy()
    expect(screen.getByText("Could not delete (2 items)")).toBeTruthy()
  })

  it("日本語表示は件数によらず同じ文言", async () => {
    const u = user()
    planMock.mockResolvedValue({ ...PLAN, candidates: [AUDIO] })
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await screen.findByRole("group")
    await expandAll(u)
    expect(screen.getByText("1 件・1.9 MB")).toBeTruthy()
    await u.click(screen.getByLabelText(`${AUDIO.path} を削除の対象にする`))
    expect(screen.getByText("選択: 1 件・1.9 MB")).toBeTruthy()
  })
})

describe("調べ終えた種類から出す・規則ごとのアコーディオン（#3607）", () => {
  type Run = { progress: (next: DobermanGroomProgress) => void; resolve: (plan: DobermanGroomPlan) => void; reject: (e: Error) => void }
  /** CLI の 1 回の実行を手で進める。呼ばれた順に runs へ積む。 */
  function deferredRuns() {
    const runs: Run[] = []
    planMock.mockImplementation(({ onProgress }: { onProgress: (next: DobermanGroomProgress) => void }) =>
      new Promise<DobermanGroomPlan>((resolve, reject) => { runs.push({ progress: onProgress, resolve, reject }) }))
    return runs
  }
  const group = (name: string) => screen.getByRole("group", { name })
  const trigger = (name: string) => within(group(name)).getByRole("button") as HTMLButtonElement
  const MIXED = "合成前の録音です（onsite.wav・remote.wav）"
  const LOGS = "この端末に残る終了済みの実行ログです"
  const OLD_AUDIO = "会議の録音です（合成済み・取り込んだ録音）"
  const CONVERSATIONS = "30日以上使っていない会話の会話用フォルダです"

  it("AC-1・Issue #350 AC-6: 実行ログが先に届けばすぐ開いて選べ、未完了の種類は「調査中」のまま確認へ進める", async () => {
    const runs = deferredRuns()
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await vi.waitFor(() => expect(runs).toHaveLength(1))
    await act(async () => runs[0].progress({ scannedRules: [4, 8], candidates: [LOG] }))

    expect(within(group(LOGS)).getByText("1 件・2.0 KB")).toBeTruthy()
    for (const name of [MIXED, OLD_AUDIO, CONVERSATIONS]) {
      expect(within(group(name)).getByText("調査中")).toBeTruthy()
      expect(trigger(name).disabled).toBe(true)
    }
    expect(next().disabled).toBe(true)
    await u.click(trigger(LOGS))
    await u.click(pick(LOG))
    expect(screen.getByText("選択: 1 件・2.0 KB")).toBeTruthy()
    expect(next().disabled).toBe(false)
    expect(screen.queryByText(/すべての種類を調べ終えると/)).toBeNull()

    await u.click(next())
    expect(screen.getByText("1 件（2.0 KB）を削除します。")).toBeTruthy()
    expect(within(group(LOGS)).getByText("1 件・2.0 KB")).toBeTruthy()
    expect(screen.queryByRole("group", { name: MIXED })).toBeNull()
  })

  it.each([
    { stage: "調査が終わっても", finish: (run: Run) => run.resolve(PLAN) },
    { stage: "調査が落ちても", finish: (run: Run) => run.reject(new Error("RuntimeError")) },
  ])("Issue #350 AC-7: 確認へ進んだ後に$stage、確認の候補と消す id は変わらない", async ({ finish }) => {
    applyMock.mockResolvedValue({ ...REPORT, deleted: [{ id: LOG.id, rule: 4, path: LOG.path, size_bytes: LOG.size_bytes }], freed_bytes: LOG.size_bytes })
    const runs = deferredRuns()
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await vi.waitFor(() => expect(runs).toHaveLength(1))
    await act(async () => runs[0].progress({ scannedRules: [4, 8], candidates: [LOG] }))
    await u.click(trigger(LOGS))
    await u.click(pick(LOG))
    await u.click(next())

    await act(async () => finish(runs[0]))
    expect(screen.getByText("1 件（2.0 KB）を削除します。")).toBeTruthy()
    expect(screen.queryByText(/候補を調べられませんでした/)).toBeNull()
    await u.click(screen.getByRole("button", { name: "削除する" }))
    await screen.findByText("削除しました: 1 件（2.0 KB）")
    expect(applyMock).toHaveBeenCalledWith({ repoRoot: expect.any(String), projectDir: DIR, ids: [LOG.id] })
    expect(screen.getByText("実行ログ husky · 2026-09-20 09:00")).toBeTruthy()
  })

  it("Issue #350 AC-8: 調べられなかった種類は「調べられませんでした」で、ほかの種類は選んで確認へ進める", async () => {
    planMock.mockResolvedValue({
      ...PLAN, candidates: [ONSITE, REMOTE, AUDIO],
      failed_units: [{ unit: "logs", rules: [4, 8], reason: "RuntimeError" }],
    })
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await screen.findByRole("group", { name: MIXED })
    expect(within(group(LOGS)).getByText("調べられませんでした")).toBeTruthy()
    expect(trigger(LOGS).disabled).toBe(true)
    expect(within(group(LOGS)).queryByRole("checkbox")).toBeNull()
    expect(screen.queryByText(/候補を調べられませんでした/)).toBeNull()
    await expandAll(u)
    await u.click(pick(AUDIO))
    await u.click(next())
    expect(screen.getByText("1 件（1.9 MB）を削除します。")).toBeTruthy()
  })

  it("Issue #350 AC-8: 候補が 0 件で 1 種類だけ調べられなかったら、「見つかりませんでした」とは言わない", async () => {
    planMock.mockResolvedValue({ ...PLAN, candidates: [], total_bytes: 0, failed_units: [{ unit: "conversations", rules: [5], reason: "OSError" }] })
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    expect(await screen.findByText("調べられませんでした")).toBeTruthy()
    expect(screen.queryByText("消してよい候補は見つかりませんでした。")).toBeNull()
  })

  it("Issue #350 AC-8: 全部の種類が調べられなかったら「候補を調べられませんでした」と「再試行」", async () => {
    planMock.mockResolvedValueOnce({
      ...PLAN, candidates: [], total_bytes: 0,
      failed_units: [
        { unit: "sessions", rules: [1, 2, 3], reason: "RuntimeError" },
        { unit: "logs", rules: [4, 8], reason: "OSError" },
        { unit: "conversations", rules: [5], reason: "RuntimeError" },
      ],
    })
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    expect(await screen.findByText("候補を調べられませんでした: RuntimeError, OSError, RuntimeError")).toBeTruthy()
    expect(screen.queryByRole("group")).toBeNull()
    await u.click(screen.getByRole("button", { name: "再試行" }))
    await screen.findByRole("group", { name: MIXED })
    expect(planMock).toHaveBeenCalledTimes(2)
  })

  it("AC-3: 先に届いた種類の開閉と選択は、残りが届いても・プランが届いても保たれ、確認の内訳は選んだものと一致する", async () => {
    const runs = deferredRuns()
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await vi.waitFor(() => expect(runs).toHaveLength(1))
    await act(async () => runs[0].progress({ scannedRules: [4, 8], candidates: [LOG] }))
    await u.click(trigger(LOGS))
    await u.click(pick(LOG))

    await act(async () => runs[0].progress({ scannedRules: [1, 2, 3, 4, 8], candidates: [ONSITE, REMOTE, AUDIO, LOG] }))
    expect(trigger(LOGS).getAttribute("aria-expanded")).toBe("true")
    expect(pick(LOG).getAttribute("aria-checked")).toBe("true")
    // 後から届いた種類は閉じたまま、閉じていても件数とサイズが分かる。
    expect(trigger(MIXED).getAttribute("aria-expanded")).toBe("false")
    expect(within(group(MIXED)).getByText("2 件・640.0 KB")).toBeTruthy()
    await u.click(trigger(MIXED))
    await u.click(pick(ONSITE))

    await act(async () => runs[0].resolve(PLAN))
    expect(trigger(LOGS).getAttribute("aria-expanded")).toBe("true")
    expect(trigger(MIXED).getAttribute("aria-expanded")).toBe("true")
    expect(pick(LOG).getAttribute("aria-checked")).toBe("true")
    expect(pick(ONSITE).getAttribute("aria-checked")).toBe("true")
    expect(screen.getByText("選択: 2 件・322.0 KB")).toBeTruthy()

    await u.click(next())
    expect(screen.getByText("2 件（322.0 KB）を削除します。")).toBeTruthy()
    expect(within(group(MIXED)).getByText("1 件・320.0 KB")).toBeTruthy()
    expect(within(group(LOGS)).getByText("1 件・2.0 KB")).toBeTruthy()
    expect(screen.queryByRole("group", { name: OLD_AUDIO })).toBeNull()
    await u.click(screen.getByRole("button", { name: "削除する" }))
    await screen.findByText("削除の結果")
    expect(applyMock).toHaveBeenCalledWith({ repoRoot: expect.any(String), projectDir: DIR, ids: [ONSITE.id, LOG.id] })
  })

  it("AC-2: 確認の段でも種類ごとに開閉でき、閉じていても種類名・件数・サイズが分かる", async () => {
    const u = await mount()
    await u.click(pick(ONSITE))
    await u.click(pick(AUDIO))
    await u.click(next())
    expect(trigger(MIXED).getAttribute("aria-expanded")).toBe("false")
    expect(trigger(OLD_AUDIO).getAttribute("aria-expanded")).toBe("false")
    expect(within(group(MIXED)).getByText("1 件・320.0 KB")).toBeTruthy()
    expect(screen.queryByText("会議 2026-11-09 10:00 · onsite.wav")).toBeNull()
    await u.click(trigger(MIXED))
    expect(screen.getByText("会議 2026-11-09 10:00 · onsite.wav")).toBeTruthy()
    expect(trigger(OLD_AUDIO).getAttribute("aria-expanded")).toBe("false")
    expect(screen.queryByText("会議 2026-10-05 10:00 · audio.wav")).toBeNull()
  })

  it.each([
    { stage: "一部の調査が完了", scannedRules: [4, 8] },
    { stage: "全種類の調査が完了", scannedRules: [1, 2, 3, 4, 5, 8] },
  ])("$stage した後に CLI が結果を返さず失敗すれば候補を取り下げ、再試行後に届いた古い途中経過を捨てる", async ({ scannedRules }) => {
    const runs = deferredRuns()
    const u = user()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await vi.waitFor(() => expect(runs).toHaveLength(1))
    await act(async () => runs[0].progress({ scannedRules, candidates: [LOG] }))
    await u.click(trigger(LOGS))
    await u.click(pick(LOG))
    expect(next().disabled).toBe(false)
    await act(async () => runs[0].reject(new Error("RuntimeError")))
    expect(screen.getByText("候補を調べられませんでした: RuntimeError")).toBeTruthy()
    expect(screen.queryByRole("group")).toBeNull()
    expect(screen.queryByRole("button", { name: "削除の確認へ進む" })).toBeNull()

    await u.click(screen.getByRole("button", { name: "再試行" }))
    await vi.waitFor(() => expect(runs).toHaveLength(2))
    await act(async () => runs[0].progress({ scannedRules: [1, 2, 3, 4, 8], candidates: [AUDIO, LOG] }))
    expect(screen.queryByText("1 件・2.0 KB")).toBeNull()
    expect(within(group(LOGS)).getByText("調査中")).toBeTruthy()
    await act(async () => runs[1].resolve({ ...PLAN, candidates: [ONSITE], total_bytes: ONSITE.size_bytes }))
    expect(screen.queryByRole("group", { name: LOGS })).toBeNull()
    expect(within(group(MIXED)).getByText("1 件・320.0 KB")).toBeTruthy()
  })

  it("英語表示: 調査中と、調べられなかった種類", async () => {
    applyLanguage("en")
    const runs = deferredRuns()
    render(<DobermanFreeUpDialog projectDir={DIR} onClose={vi.fn()} />)
    await vi.waitFor(() => expect(runs).toHaveLength(1))
    await act(async () => runs[0].progress({ scannedRules: [4, 8], candidates: [LOG] }))
    expect(screen.getAllByText("Scanning")).toHaveLength(4) // 1〜3・5（7 は欠番、Issue #567）
    expect(screen.getByText("1 item · 2.0 KB")).toBeTruthy()
    await act(async () => runs[0].resolve({ ...PLAN, candidates: [LOG], failed_units: [{ unit: "conversations", rules: [5], reason: "OSError" }] }))
    expect(screen.getByText("Could not be checked")).toBeTruthy()
    expect(document.body.textContent).not.toMatch(/[぀-ヿ]/)
  })
})
