// groom の helper（#3209）: CLI の引数の並びと、envelope の受け取り方。
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { DoggiesEnvelope } from "./doggies"

type SpawnOptions = { args: string[]; onEvent: (envelope: DoggiesEnvelope) => void; onClose: () => void }
const { spawnMock } = vi.hoisted(() => ({ spawnMock: vi.fn() }))
vi.mock("./doggies", () => ({ spawnDoggies: spawnMock }))
vi.mock("./project-settings", () => ({ getProjectSetting: async () => "codex" }))

import { runDobermanAutoPatrol, runDobermanGroomApply, runDobermanGroomPlan, runDobermanPatrol, runDobermanSniff } from "./doberman"
import type { DobermanBrokenLink, DobermanDuplicateId, DobermanMinutesStatus, DobermanMismatchedTag, DobermanWorkSniffCounts } from "./doberman"
import sniffOutput from "./doberman-sniff-output.fixture.jsonl?raw"

const envelope = (event: string, payload: unknown, level = "info") => ({ ts: "t", level, stage: null, event, payload }) as DoggiesEnvelope
/** spawn されたら、渡した envelope を順に流してから閉じる。 */
const emits = (...envelopes: DoggiesEnvelope[]) =>
  spawnMock.mockImplementation(async (options: SpawnOptions) => {
    for (const item of envelopes) options.onEvent(item)
    options.onClose()
    return {}
  })

beforeEach(() => { spawnMock.mockReset() })

describe("groom の helper（#3209）", () => {
  it("プラン作成は --only を付けず、groom_planned の payload を返す", async () => {
    const plan = { candidates: [], excluded: [], total_bytes: 0, plan_path: "p", notice: "n" }
    emits(envelope("stream_started", {}), envelope("groom_planned", plan))
    await expect(runDobermanGroomPlan({ repoRoot: "/repo", projectDir: "/project" })).resolves.toEqual(plan)
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "groom", "--json", "--", "/project"])
  })

  it("onProgress を渡すと --progress を付け、届いた単位を規則の順に組み立てて渡す。結果は groom_planned（#3607）", async () => {
    const item = (rule: number, path: string) => ({ id: `r${rule}:${path}`, rule, path, kind: "file", size_bytes: 1, reason: "x", reason_text: "", loses: "" })
    const plan = { candidates: [item(1, "a"), item(4, "b"), item(5, "c")], excluded: [], total_bytes: 3, plan_path: "p", notice: "n" }
    emits(
      envelope("groom_scanned", { unit: "conversations", rules: [5], candidates: [item(5, "c")], total_bytes: 1 }),
      envelope("groom_scanned", { unit: "logs", rules: [4], candidates: [item(4, "b")], total_bytes: 1 }),
      envelope("groom_scanned", { unit: "sessions", rules: [1, 2, 3], candidates: [item(1, "a")], total_bytes: 1 }),
      envelope("groom_planned", plan),
      envelope("groom_scanned", { unit: "logs", rules: [4], candidates: [item(4, "late")], total_bytes: 1 }),
    )
    const onProgress = vi.fn()
    await expect(runDobermanGroomPlan({ repoRoot: "/repo", projectDir: "/project", onProgress })).resolves.toEqual(plan)
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "groom", "--json", "--progress", "--", "/project"])
    expect(onProgress.mock.calls.map(([p]) => p.scannedRules)).toEqual([[5], [4, 5], [1, 2, 3, 4, 5]])
    expect(onProgress.mock.calls.at(-1)![0].candidates.map((c: { id: string }) => c.id)).toEqual(["r1:a", "r4:b", "r5:c"])
    // groom_planned の後に届いた行は渡さない。
    expect(onProgress).toHaveBeenCalledTimes(3)
  })

  it("途中経過の後でも error の envelope なら失敗にする（プランは無い）", async () => {
    emits(
      envelope("groom_scanned", { unit: "logs", rules: [4], candidates: [], total_bytes: 0 }),
      envelope("error", { message: "RuntimeError: boom" }, "error"),
    )
    await expect(runDobermanGroomPlan({ repoRoot: "/repo", projectDir: "/project", onProgress: vi.fn() })).rejects.toThrow("boom")
  })

  it("適用は選んだ id を --only で並べ、プロジェクトの前の -- より前に置く", async () => {
    const report = { deleted: [], kept: [], failed: [{ id: "a", rule: 1, path: "x", reason: "PermissionError" }], freed_bytes: 0 }
    emits(envelope("groom_applied", report))
    await expect(runDobermanGroomApply({ repoRoot: "/repo", projectDir: "/project", ids: ["r1:a:onsite.wav", "r4:husky:b"] })).resolves.toEqual(report)
    expect(spawnMock.mock.calls[0][0].args).toEqual([
      "doberman", "groom", "--json", "--only", "r1:a:onsite.wav", "--only", "r4:husky:b", "--", "/project",
    ])
  })

  it("一部が消えなかった（level は error、終了コード 1）ときも、結果の内訳を返す（#3256）", async () => {
    const report = {
      deleted: [{ id: "r3:a:audio.wav", rule: 3, path: "p", size_bytes: 10 }],
      kept: [{ id: "r3:x:audio.wav", reason: "not_in_plan" }], failed: [], freed_bytes: 10,
    }
    emits(envelope("groom_applied", report, "error"))
    await expect(runDobermanGroomApply({ repoRoot: "/repo", projectDir: "/project", ids: ["r3:a:audio.wav", "r3:x:audio.wav"] })).resolves.toEqual(report)
  })

  it("error の envelope（プランが無いなど）は CLI の文言で失敗にする", async () => {
    emits(envelope("error", { message: "保存済みのプランを読めません（plan_missing）", reason: "plan_missing" }, "error"))
    await expect(runDobermanGroomApply({ repoRoot: "/repo", projectDir: "/project", ids: ["x"] })).rejects.toThrow("plan_missing")
  })

  it("何も選んでいなければ CLI を起動しない", async () => {
    await expect(runDobermanGroomApply({ repoRoot: "/repo", projectDir: "/project", ids: [] })).rejects.toThrow()
    expect(spawnMock).not.toHaveBeenCalled()
  })
})

describe("調べるだけの helper（doberman sniff、#3399）", () => {
  it("doberman sniff を起動し、sniff_completed の未反映の議事録と件数を返す", async () => {
    const counts = { minutes: { incomplete: 1, complete: 0, unsupported: 0, index: "stale", movable: 1 } }
    const unreviewed = [{ path: "1_Communication/Minutes/a.md", kind: "new" }]
    emits(envelope("sniff_completed", { unreviewed, sniff: counts }))
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project" })).resolves.toEqual({ unreviewed, sniff: counts })
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "sniff", "--json", "--", "/project"])
  })

  it("#3434: onProgress を渡すと --progress を付け、確定した分を組み立てて順に渡し、結果は完了の内容にする", async () => {
    const unreviewed = [{ path: "1_Communication/Minutes/a.md", kind: "new" }]
    const minutes = { incomplete: 1, complete: 0, unsupported: 0, index: "stale", movable: 1 }
    const work = { error: "PermissionError" }
    const indexes = [{ target: "work", pages: [".doggies/index/work/ALL_INDEX.md"] }]
    const completed = { unreviewed, indexes, sniff: { minutes, work } }
    emits(
      envelope("stream_started", {}),
      envelope("sniff_unreviewed", { unreviewed, indexes, targets: ["minutes", "work"] }),
      envelope("sniff_counted", { target: "minutes", counts: minutes }),
      envelope("sniff_counted", { target: "work", counts: work }),
      envelope("sniff_completed", completed),
    )
    const onProgress = vi.fn()
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress })).resolves.toEqual(completed)
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "sniff", "--json", "--progress", "--", "/project"])
    expect(onProgress.mock.calls.map(([status]) => status)).toEqual([
      { unreviewed, indexes, sniff: {}, pending: ["minutes", "work"] },
      { unreviewed, indexes, sniff: { minutes }, pending: ["work"] },
      { unreviewed, indexes, sniff: { minutes, work }, pending: [] },
    ])
    // AC-2: 途中経過の最終値は完了の内容と同じ。
    const last = onProgress.mock.calls.at(-1)![0]
    expect({ unreviewed: last.unreviewed, indexes: last.indexes, sniff: last.sniff }).toEqual(completed)
  })

  it("#3677: 基本文脈の字数 key_context を途中経過と完了結果の両方で渡す", async () => {
    const unreviewed: [] = []
    const key_context = { files: { "charter.md": 4001, "stakeholders.md": 1000 }, total: 5001, limit: 5000, over: true, unreadable: [] }
    const completed = { unreviewed, key_context, sniff: {} }
    emits(
      envelope("sniff_unreviewed", { unreviewed, key_context, targets: [] }),
      envelope("sniff_completed", completed),
    )
    const onProgress = vi.fn()
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress })).resolves.toEqual(completed)
    expect(onProgress.mock.calls[0][0].key_context).toEqual(key_context)
  })

  it("提案台帳の状態を整備件数とは別に渡す", async () => {
    const unreviewed: [] = []
    const ledger = { waiting: [{ kind: "proposal", chat_key: "sk1-pending", consent: "apply" }], proposal_check_failed: true }
    const completed = { unreviewed, sniff: {} }
    emits(
      envelope("sniff_unreviewed", { unreviewed, targets: [], ...ledger }),
      envelope("sniff_completed", { ...completed, ...ledger }),
    )
    const onProgress = vi.fn()
    const onProposalLedger = vi.fn()
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress, onProposalLedger }))
      .resolves.toEqual(completed)
    expect(onProgress).toHaveBeenCalledWith({ ...completed, pending: [] })
    expect(onProposalLedger.mock.calls).toEqual([
      [{ waiting: [{ kind: "proposal", chat_key: "sk1-pending", consent: "apply" }], checkFailed: true }],
      [{ waiting: [{ kind: "proposal", chat_key: "sk1-pending", consent: "apply" }], checkFailed: true }],
    ])
  })

  it("#3551: 探し方の候補の件数 track を途中経過の最初から完了まで写す。読めなければ error のまま渡す", async () => {
    const unreviewed: never[] = []
    const minutes = { incomplete: 0, complete: 0, unsupported: 0, index: "fresh", movable: 0 }
    emits(
      envelope("sniff_unreviewed", { unreviewed, targets: ["minutes"], track: { candidates: 2 } }),
      envelope("sniff_counted", { target: "minutes", counts: minutes }),
      envelope("sniff_completed", { unreviewed, sniff: { minutes }, track: { candidates: 2 } }),
    )
    const onProgress = vi.fn()
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress }))
      .resolves.toEqual({ unreviewed, sniff: { minutes }, track: { count: 2 } })
    expect(onProgress.mock.calls.map(([status]) => status.track)).toEqual([{ count: 2 }, { count: 2 }])
    emits(envelope("sniff_completed", { unreviewed, sniff: {}, track: { error: "JSONDecodeError" } }))
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project" })).resolves.toEqual({ unreviewed, sniff: {}, track: { error: "JSONDecodeError" } })
  })

  it.each([
    { wire: { candidates: 1, reviews: 2 }, expected: { count: 3 } },
    { wire: { candidates: 9, reviews: 8, proposals: [] }, expected: { count: 0, proposals: [] } },
    { wire: { candidates: 9, proposals: [{ id: "t1", kind: "unavailable", titles: [] }] },
      expected: { count: 1, proposals: [{ id: "t1", kind: "unavailable", titles: [] }] } },
  ])("一覧の行数を使い、件数のみの旧 CLI に対応する（#3649）", async ({ wire, expected }) => {
    const onProgress = vi.fn()
    const unreviewed: [] = []
    emits(
      envelope("sniff_unreviewed", { unreviewed, targets: ["minutes"], track: wire }),
      envelope("sniff_completed", { unreviewed, sniff: {}, track: wire }),
    )
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress }))
      .resolves.toMatchObject({ track: expected })
    expect(onProgress).toHaveBeenCalledWith(expect.objectContaining({ track: expected }))
  })

  it("#3551: 古い CLI で track が無ければ、結果にも項目を作らない", async () => {
    emits(envelope("sniff_completed", { unreviewed: [], sniff: {} }))
    const status = await runDobermanSniff({ repoRoot: "/repo", projectDir: "/project" })
    expect(Object.hasOwn(status, "track")).toBe(false)
  })

  it("#3434: 途中経過の後に完了せず閉じたら失敗にする（途中経過は渡し済み）", async () => {
    emits(envelope("sniff_unreviewed", { unreviewed: [], targets: ["minutes"] }))
    const onProgress = vi.fn()
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress })).rejects.toThrow("closed without emitting a result")
    expect(onProgress).toHaveBeenCalledTimes(1)
  })

  it("整備の完了 patrol_completed は、調べた結果として受け取らない", async () => {
    emits(envelope("patrol_completed", { target: "minutes" }))
    await expect(runDobermanSniff({ repoRoot: "/repo", projectDir: "/project" })).rejects.toThrow()
  })
})

describe("整備の helper（#3208）", () => {
  it("案件を開くと差分整備を起動し、完了状態を受け取る", async () => {
    emits(envelope("patrol_all_completed", { outcome: "done" }))
    const onResult = vi.fn()
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", onResult, onClose: vi.fn(), onError: vi.fn() })
    await vi.waitFor(() => expect(onResult).toHaveBeenCalledWith("done"))
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "patrol", "--backend", "codex", "--auto", "--json", "--", "/project"])
  })

  const start = () => {
    const handlers = { onResult: vi.fn(), onClose: vi.fn(), onError: vi.fn() }
    const run = runDobermanPatrol({ repoRoot: "/repo", projectDir: "/project", target: "minutes", ...handlers })
    return { run, ...handlers }
  }

  it("プロジェクトの backend と上限 20 件（判断も 20 件）を明示して起動し、patrol_completed を結果として渡す", async () => {
    const result = { target: "minutes", tag: { outcome: "processed", processed: 1, failed: 0, remaining: 0 }, index: { outcome: "written" } }
    emits(envelope("patrol_completed", result))
    const { onResult, onClose } = start()
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(onResult).toHaveBeenCalledWith(result)
    const options = spawnMock.mock.calls[0][0]
    expect(options.args).toEqual(["doberman", "patrol", "--backend", "codex", "--json", "--target", "minutes", "--limit", "20", "--judge-limit", "20", "--", "/project"])
    expect(options.secretCapabilities).toEqual(["codex"])
  })

  it("#3433: 50 件を選んだら補完の上限だけを 50 件にし、しまう先の判断は 20 件のままにする", async () => {
    emits(envelope("patrol_completed", { target: "data" }))
    const onClose = vi.fn()
    runDobermanPatrol({ repoRoot: "/repo", projectDir: "/project", target: "data", limit: 50, onResult: vi.fn(), onClose, onError: vi.fn() })
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "patrol", "--backend", "codex", "--json", "--target", "data", "--limit", "50", "--judge-limit", "20", "--", "/project"])
  })

  it("error の envelope は失敗として渡す", async () => {
    emits(envelope("error", { message: "directory not found: /project" }, "error"))
    const { onError } = start()
    await vi.waitFor(() => expect(onError).toHaveBeenCalled())
    expect(String(onError.mock.calls[0][0])).toContain("directory not found")
  })

  it("起動前に止めたら、起動したプロセスをすぐ落とす", async () => {
    const kill = vi.fn().mockResolvedValue(undefined)
    spawnMock.mockResolvedValue({ kill })
    const { run } = start()
    run.cancel()
    await vi.waitFor(() => expect(kill).toHaveBeenCalled())
  })
})

// Issue #94 AC-8: 実際の `doberman sniff --json --progress` の出力（scripts/uat_fixture_tag_problems.py の案件で実行し、
// 案件のパスだけを /project に置き換えて保存したもの）を、画面と同じ読み方で読み、型の欄と過不足が無いことを確かめる。
// 型の欄の一覧は Record<keyof …, true> で書くので、型に欄を足し引きすると、この表も直さないとコンパイルが通らない。

const SNIFF_COUNT_KEYS: Record<keyof DobermanWorkSniffCounts, true> = {
  incomplete: true, absent: true, complete: true, mismatched: true, unreadable: true, index: true,
  mismatched_items: true, duplicates: true, duplicates_total: true, broken_links: true, broken_links_total: true,
  movable: true, maintenance: true, bury: true,
}
const keysOf = (value: object) => Object.keys(value).sort()

describe("sniff --json の実際の出力を型どおりに読む（Issue #94 AC-8）", () => {
  it("途中経過と完了のどちらでも、対象ごとの欄が型の欄と一致し、一覧の要素も型の形をしている", async () => {
    const envelopes = sniffOutput.trim().split("\n").map(line => JSON.parse(line) as DoggiesEnvelope)
    expect(envelopes.map(e => e.event)).toEqual(["sniff_unreviewed", "sniff_counted", "sniff_counted", "sniff_counted", "sniff_completed"])
    emits(...envelopes)
    const progress: DobermanMinutesStatus[] = []
    const status = await runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress: p => progress.push(p) })
    for (const read of [...progress.slice(1), status]) {
      for (const counts of Object.values(read.sniff ?? {})) {
        expect(counts && "error" in counts).toBe(false)
        for (const key of keysOf(counts!)) expect(SNIFF_COUNT_KEYS, key).toHaveProperty(key)
      }
    }
    // 使えないユースケースの定義（Issue #93）は途中経過にも完了にも同じ値で載る
    expect(progress[0].usecase_definitions).toEqual(status.usecase_definitions)
    expect(status.usecase_definitions?.rejected).toEqual([{ name: "legacy", reason: "legacy_find", keyword: null, location: "find" }])
    const work = status.sniff!.work as DobermanWorkSniffCounts
    expect(work.mismatched).toBe(1)
    const mismatched: DobermanMismatchedTag = work.mismatched_items![0]
    expect(keysOf(mismatched)).toEqual(["path", "reasons"])
    expect(mismatched).toEqual({ path: "3_Work/20261102_1000_古い形/", reasons: ["unknown_key"] })
    const duplicate: DobermanDuplicateId = work.duplicates![0]
    expect(keysOf(duplicate)).toEqual(["id", "paths"])
    expect(duplicate.paths).toEqual(["3_Work/20261202_1000_元/", "3_Work/20261202_1000_写し/"])
    const broken: DobermanBrokenLink = work.broken_links![0]
    expect(keysOf(broken)).toEqual(["field", "path", "target"])
    expect(broken.field).toBe("routine")
    expect([work.duplicates_total, work.broken_links_total]).toEqual([1, 1])
    expect(status.indexes).toContainEqual({ target: "routine", pages: [".doggies/index/routine/ALL_INDEX.md"] })
  })
})
