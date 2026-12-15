// groom の helper（#3209）: CLI の引数の並びと、envelope の受け取り方。
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { DoggiesEnvelope } from "./doggies"

type SpawnOptions = { args: string[]; onEvent: (envelope: DoggiesEnvelope) => void; onClose: () => void }
const { spawnMock } = vi.hoisted(() => ({ spawnMock: vi.fn() }))
vi.mock("./doggies", () => ({ spawnDoggies: spawnMock }))
vi.mock("./project-settings", () => ({ getProjectSetting: async () => "codex" }))

import { dobermanPatrolRun, runDobermanAutoPatrol, runDobermanGroomApply, runDobermanGroomPlan, runDobermanPatrol, runDobermanPatrolDue, runDobermanSniff } from "./doberman"
import type { DobermanBrokenLink, DobermanDuplicateId, DobermanMinutesStatus, DobermanMismatchedTag, DobermanPatrolAllResult, DobermanPatrolRun, DobermanPatrolTargetRun, DobermanWorkSniffCounts } from "./doberman"
import patrolOutput from "./doberman-patrol-output.fixture.jsonl?raw"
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

  it("Issue #113: 古い CLI が track を返しても、途中経過にも結果にも項目を作らない", async () => {
    const unreviewed: never[] = []
    emits(
      envelope("sniff_unreviewed", { unreviewed, targets: ["minutes"], track: { candidates: 2 } }),
      envelope("sniff_completed", { unreviewed, sniff: {}, track: { candidates: 2 } }),
    )
    const onProgress = vi.fn()
    const status = await runDobermanSniff({ repoRoot: "/repo", projectDir: "/project", onProgress })
    expect(Object.hasOwn(status, "track")).toBe(false)
    expect(onProgress.mock.calls.every(([progress]) => !Object.hasOwn(progress, "track"))).toBe(true)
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
    emits(envelope("patrol_all_completed", { outcome: "done", checked_at: "2026-12-15T10:00:00+09:00" }))
    const onResult = vi.fn()
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", onResult, onClose: vi.fn(), onError: vi.fn() })
    // 整備を終えたときに CLI が添える確認日時も渡す（#225）
    await vi.waitFor(() => expect(onResult).toHaveBeenCalledWith(expect.objectContaining({ outcome: "done", checkedAt: "2026-12-15T10:00:00+09:00" })))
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
  incomplete: true, absent: true, complete: true, tagged: true, mismatched: true, unreadable: true, index: true,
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

// Issue #233: 案件を開いたときの `patrol --due` の last と、一括整備の終了の知らせ patrol_all_completed を、同じ一括整備の
// 記録として読む。fixture は実際の `doberman patrol --all --json` と続く `patrol --due --json` の出力（uat の sniff-rows の
// データが拒否される案件の写しで実行。議事録は LLM に届かず呼び出しの失敗が残った）。
describe("一括整備の記録を、開いたときと終えたときで同じに読む（Issue #233）", () => {
  const [completedLine, dueLine] = patrolOutput.trim().split("\n").map(line => JSON.parse(line) as DoggiesEnvelope)
  const RUN_KEYS: Record<keyof DobermanPatrolRun, true> = {
    run_id: true, trigger: true, outcome: true, reason: true, started_at: true, finished_at: true, stopped_at: true,
    auto_stopped_at: true, targets: true,
  }
  const TARGET_KEYS: Record<keyof DobermanPatrolTargetRun, true> = {
    state: true, reason: true, batches: true, processed: true, written: true, failed: true, remaining: true,
  }
  const finishWith = async (item: DoggiesEnvelope, manual = true) => {
    emits(item)
    const onResult = vi.fn<(result: DobermanPatrolAllResult) => void>()
    const onClose = vi.fn()
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", manual, onResult, onClose, onError: vi.fn() })
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled())
    return onResult.mock.calls.at(-1)?.[0]
  }
  const due = (payload: unknown) => { emits(envelope("patrol_due", payload)); return runDobermanPatrolDue({ repoRoot: "/repo", projectDir: "/project" }) }
  const run = (over: Partial<DobermanPatrolRun> = {}): DobermanPatrolRun => ({
    run_id: "20261215-090000-patrol-all", trigger: "auto", outcome: "done", reason: null,
    started_at: "2026-12-15T09:00:00+09:00", finished_at: "2026-12-15T09:05:00+09:00", stopped_at: null, auto_stopped_at: null,
    targets: { data: { state: "done", batches: 1, processed: 2, written: 2, failed: 0, remaining: 0 } }, ...over,
  })

  it("AC-2: 実際の出力で、終了の知らせと次に開いたときの last が同じ実行・同じ対象別の結果になる。欄は型と一致する", async () => {
    // 受け取り口が渡す run を、そのまま次に開いたときの last と比べる（画面が受け取る形）
    const completed = await finishWith(completedLine)
    const opened = await due(dueLine.payload)
    const fromCompleted = completed?.run
    expect(fromCompleted).toBeTruthy()
    expect(completed).toMatchObject({ outcome: "unfinished", reason: "failures_left", checkedAt: undefined })
    expect(opened.last).toEqual(fromCompleted)
    expect(opened.last?.trigger).toBe("manual")
    expect(Object.keys(fromCompleted!).every(key => key in RUN_KEYS)).toBe(true)
    for (const entry of Object.values(fromCompleted!.targets)) expect(Object.keys(entry!).every(key => key in TARGET_KEYS)).toBe(true)
    // 呼び出しの失敗が残った議事録は止まり、件数と残りを持つ。止めた理由は対象ではなく実行の reason にある
    expect(fromCompleted!.outcome).toBe("unfinished")
    expect(fromCompleted!.reason).toBe("failures_left")
    expect(fromCompleted!.targets.minutes).toEqual({ state: "halted", batches: 2, processed: 1, written: 0, failed: 1, remaining: 1 })
    expect(fromCompleted!.targets.minutes?.reason).toBeUndefined()
  })

  it("AC-2: 自動整備の知らせは確認日時を記録とは別に持ち、記録には混ぜない", async () => {
    const completed = await finishWith(envelope("patrol_all_completed", { ...run(), checked_at: "2026-12-15T08:59:00+09:00" }), false)
    expect(completed).toEqual({ outcome: "done", reason: null, checkedAt: "2026-12-15T08:59:00+09:00", run: run() })
    expect((await due({ due: false, reason: "not_yet", last: run() })).last).toEqual(completed?.run)
  })

  it("AC-1: 調べ直さなかった到達（recently_checked）でも前回の結果が取れ、今回の判定と前回の実行が混ざらない", async () => {
    const opened = await due({ due: false, reason: "recently_checked", checked_at: "2026-12-15T10:00:00+09:00", last: run() })
    expect(opened).toEqual({ due: false, reason: "recently_checked", checkedAt: "2026-12-15T10:00:00+09:00", last: run() })
    expect(opened.last?.reason).toBeNull()
    expect(opened.last?.started_at).toBe("2026-12-15T09:00:00+09:00")
  })

  it("AC-3: データだけ・対象が left / rejected・失敗件数ありを、成功で補わずそのまま保持する。残り不明と 0 件は別", async () => {
    const targets: DobermanPatrolRun["targets"] = {
      data: { state: "rejected", batches: 1, processed: 0, written: 0, failed: 0, remaining: null },
      work: { state: "left", reason: "tried_this_run", batches: 3, processed: 9, written: 6, failed: 3, remaining: 3 },
    }
    const opened = await due({ due: false, reason: "not_yet", last: run({ targets }) })
    expect(opened.last?.outcome).toBe("done")
    expect(opened.last?.targets).toEqual(targets)
    expect(opened.last?.targets.minutes).toBeUndefined()
    expect(opened.last?.targets.data?.remaining).toBeNull()
    expect(Object.keys((await due({ due: false, reason: "not_yet", last: run() })).last!.targets)).toEqual(["data"])
    expect((await due({ due: false, reason: "not_yet", last: run() })).last?.targets.data?.remaining).toBe(0)
  })

  it("AC-4: 台帳なし・起動種別の無い旧台帳・実行中・未完了・利用者停止を、読める欄だけで返し正常終了にしない", async () => {
    expect((await due({ due: true, reason: "first", last: null })).last).toBeNull()
    const legacy: Partial<DobermanPatrolRun> = run()
    delete legacy.trigger
    const old = (await due({ due: false, reason: "not_yet", last: legacy })).last
    expect(old).toEqual(legacy)
    expect(old?.trigger).toBeUndefined()
    const running = run({ outcome: "running", finished_at: null, targets: { minutes: { state: "running", batches: 0, processed: 0, written: 0, failed: 0, remaining: null } } })
    expect(await due({ due: false, reason: "running", last: running })).toEqual({ due: false, reason: "running", checkedAt: undefined, last: running })
    const unfinished = run({ outcome: "unfinished", reason: "provider_limit", targets: { minutes: { state: "halted", batches: 1, processed: 1, written: 0, failed: 1, remaining: 4 } } })
    expect((await due({ due: true, reason: "resume", last: unfinished })).last).toEqual(unfinished)
    const stopped = run({ outcome: "stopped_by_user", reason: "user_stop", stopped_at: "2026-12-15T09:03:00+09:00", finished_at: "2026-12-15T09:03:00+09:00" })
    expect((await due({ due: false, reason: "stopped_today", last: stopped })).last).toEqual(stopped)
  })

  it("AC-4: 競合や時期でないため始めなかった知らせは実行の記録なしとし、始めなかった理由を保持する", async () => {
    const skipped = await finishWith(envelope("patrol_all_completed", { outcome: "done", reason: "running" }))
    expect(skipped).toEqual({ outcome: "done", reason: "running", checkedAt: undefined, run: null })
    expect(dobermanPatrolRun({ outcome: "done", reason: "not_yet", run_id: "r" })).toBeNull()
    expect(dobermanPatrolRun({ outcome: "done", run_id: "r", targets: [] as unknown as DobermanPatrolRun["targets"] })).toBeNull()
  })

  it("AC-5: 結果を得るのに既存のコマンド以外を呼ばない（開いたときは --due 1 回、終えたときは一括整備 1 回）", async () => {
    await due(dueLine.payload)
    expect(spawnMock.mock.calls.map(call => call[0].args)).toEqual([["doberman", "patrol", "--due", "--json", "--", "/project"]])
    spawnMock.mockClear()
    await finishWith(completedLine)
    expect(spawnMock.mock.calls.map(call => call[0].args)).toEqual([["doberman", "patrol", "--backend", "codex", "--all", "--json", "--", "/project"]])
  })
})
