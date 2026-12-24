// groom の helper（#3209）: CLI の引数の並びと、envelope の受け取り方。
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { DoggiesEnvelope } from "./doggies"

type SpawnOptions = { args: string[]; onEvent: (envelope: DoggiesEnvelope) => void; onClose: () => void }
const { spawnMock } = vi.hoisted(() => ({ spawnMock: vi.fn() }))
vi.mock("./doggies", () => ({ spawnDoggies: spawnMock }))
vi.mock("./project-settings", () => ({ getProjectSetting: async () => "codex" }))

import { dobermanPatrolRun, runDobermanAutoPatrol, runDobermanRebuildIndexes, runDobermanGroomApply, runDobermanGroomPlan, runDobermanContextStatus, runDobermanPatrolDue } from "./doberman"
import type { DobermanBrokenLink, DobermanDuplicateId, DobermanContextStatus, DobermanPatrolAllResult, DobermanPatrolRun, DobermanPatrolTargetRun, DobermanTagProblems } from "./doberman"
import patrolOutput from "./doberman-patrol-output.fixture.jsonl?raw"
import contextStatusOutput from "./doberman-context-status-output.fixture.jsonl?raw"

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
  it("候補の調査は --only を付けず、groom_planned の payload を返す", async () => {
    const plan = { candidates: [], excluded: [], total_bytes: 0, failed_units: [], notice: "n" }
    emits(envelope("stream_started", {}), envelope("groom_planned", plan))
    await expect(runDobermanGroomPlan({ repoRoot: "/repo", projectDir: "/project" })).resolves.toEqual(plan)
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "groom", "--json", "--", "/project"])
  })

  it("onProgress を渡すと --progress を付け、届いた単位を規則の順に組み立てて渡す。結果は groom_planned（#3607）", async () => {
    const item = (rule: number, path: string) => ({ id: `r${rule}:${path}`, rule, path, kind: "file", size_bytes: 1, reason: "x", reason_text: "", loses: "" })
    const plan = { candidates: [item(1, "a"), item(4, "b"), item(5, "c")], excluded: [], total_bytes: 3, failed_units: [], notice: "n" }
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

  it("調べられなかった単位があっても（level は error、終了コード 1）、failed_units つきの結果で解決する（Issue #350）", async () => {
    const plan = { candidates: [], excluded: [], total_bytes: 0, failed_units: [{ unit: "logs", rules: [4], reason: "RuntimeError" }], notice: "n" }
    emits(
      envelope("groom_scanned", { unit: "sessions", rules: [1, 2, 3], candidates: [], total_bytes: 0 }),
      envelope("groom_planned", plan, "error"),
    )
    await expect(runDobermanGroomPlan({ repoRoot: "/repo", projectDir: "/project", onProgress: vi.fn() })).resolves.toEqual(plan)
  })

  it("途中経過の後でも error の envelope なら失敗にする（CLI を起動できない・結果が返らないとき）", async () => {
    emits(
      envelope("groom_scanned", { unit: "logs", rules: [4], candidates: [], total_bytes: 0 }),
      envelope("error", { message: "RuntimeError: boom" }, "error"),
    )
    await expect(runDobermanGroomPlan({ repoRoot: "/repo", projectDir: "/project", onProgress: vi.fn() })).rejects.toThrow("boom")
  })

  it("適用は全 ID を JSON 1 行で標準入力に渡し、起動は 1 回だけ", async () => {
    const report = { deleted: [], kept: [], failed: [{ id: "a", rule: 1, path: "x", reason: "PermissionError" }], freed_bytes: 0 }
    emits(envelope("groom_applied", report))
    await expect(runDobermanGroomApply({ repoRoot: "/repo", projectDir: "/project", ids: ["r1:a:onsite.wav", "r4:husky:b"] })).resolves.toEqual(report)
    expect(spawnMock).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      args: ["doberman", "groom", "--json", "--only-stdin", "--", "/project"],
      stdinLine: JSON.stringify(["r1:a:onsite.wav", "r4:husky:b"]),
      stdinItemCount: 2,
    }))
  })

  it("一部が消えなかった（level は error、終了コード 1）ときも、結果の内訳を返す（#3256）", async () => {
    const report = {
      deleted: [{ id: "r3:a:audio.wav", rule: 3, path: "p", size_bytes: 10 }],
      kept: [{ id: "r3:x:audio.wav", rule: 3, reason: "path_not_allowed" }], failed: [], freed_bytes: 10,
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

describe("整備欄の読み取り（doberman context-proposal --status、#237）", () => {
  it("doberman context-proposal --status を 1 回起動し、context_proposal_status の内容を返す。sniff は起動しない", async () => {
    const contextStatus = { key_context: { files: {}, total: 0, limit: 5000, over: false, unreadable: [] }, waiting: [] }
    emits(envelope("stream_started", {}), envelope("context_proposal_status", contextStatus))
    await expect(runDobermanContextStatus({ repoRoot: "/repo", projectDir: "/project" })).resolves.toEqual(contextStatus)
    expect(spawnMock.mock.calls.map(([options]) => options.args)).toEqual([["doberman", "context-proposal", "--status", "--", "/project"]])
  })

  it("完了せずに閉じた・error の envelope は失敗にする", async () => {
    emits()
    await expect(runDobermanContextStatus({ repoRoot: "/repo", projectDir: "/project" })).rejects.toThrow("closed without emitting a result")
    emits(envelope("error", { message: "RuntimeError: boom" }, "error"))
    await expect(runDobermanContextStatus({ repoRoot: "/repo", projectDir: "/project" })).rejects.toThrow("boom")
  })
})

describe("整備の helper（#3208）", () => {
  it("案件を開くと差分整備を起動し、完了状態を受け取る", async () => {
    emits(envelope("patrol_all_completed", { outcome: "done" }))
    const onResult = vi.fn()
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", onResult, onClose: vi.fn(), onError: vi.fn() })
    await vi.waitFor(() => expect(onResult).toHaveBeenCalledWith({ outcome: "done", reason: null, run: null }))
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "patrol", "--backend", "codex", "--auto", "--json", "--", "/project"])
  })

  it("Issue #506: 自動反映の直後に割り当てた整理の会話を、終わりを待たずに渡す", async () => {
    const tidy = { chat_key: "sk1-tidy", text: "整理して" }
    emits(envelope("patrol_all_completed", { outcome: "done" }), envelope("context_tidy_assigned", tidy))
    const calls: string[] = []
    const onTidyAssigned = vi.fn(() => calls.push("tidy"))
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", onResult: vi.fn(), onTidyAssigned, onClose: () => calls.push("close"), onError: vi.fn() })
    await vi.waitFor(() => expect(calls).toEqual(["tidy", "close"]))
    expect(onTidyAssigned).toHaveBeenCalledWith(tidy)
  })

  it("#238 AC-8: 判定の確認の識別子を --check-id で自動整備に返し、手動の --all には付けない", async () => {
    emits(envelope("patrol_due", { due: true, reason: "changed", check_id: "0f1e", last: null }))
    expect(await runDobermanPatrolDue({ repoRoot: "/repo", projectDir: "/project" })).toMatchObject({ due: true, checkId: "0f1e" })
    emits(envelope("patrol_all_completed", { outcome: "done" }))
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", checkId: "0f1e", onResult: vi.fn(), onClose: vi.fn(), onError: vi.fn() })
    await vi.waitFor(() => expect(spawnMock.mock.calls).toHaveLength(2))
    expect(spawnMock.mock.calls.at(-1)?.[0].args).toEqual(["doberman", "patrol", "--backend", "codex", "--auto", "--check-id", "0f1e", "--json", "--", "/project"])
    emits(envelope("patrol_all_completed", { outcome: "done" }))
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", manual: true, checkId: "0f1e", onResult: vi.fn(), onClose: vi.fn(), onError: vi.fn() })
    await vi.waitFor(() => expect(spawnMock.mock.calls).toHaveLength(3))
    expect(spawnMock.mock.calls.at(-1)?.[0].args).toContain("--all")
    expect(spawnMock.mock.calls.at(-1)?.[0].args).not.toContain("--check-id")
  })

  // 手動の整備も一括（`--all`）だけ（#236）。対象別の `--target` は Desktop から起動しない。
  const start = () => {
    const handlers = { onResult: vi.fn(), onClose: vi.fn(), onError: vi.fn() }
    const run = runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", manual: true, ...handlers })
    return { run, ...handlers }
  }

  it("#236: 手動の整備は --all で起動し、--target・--limit を渡さない", async () => {
    emits(envelope("patrol_all_completed", { outcome: "done" }))
    const { onClose } = start()
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(spawnMock.mock.calls[0][0].args).toEqual(["doberman", "patrol", "--backend", "codex", "--all", "--json", "--", "/project"])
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

// 型の欄の一覧は Record<keyof …, true> で書くので、型に欄を足し引きすると、表も直さないとコンパイルが通らない（Issue #94 AC-8）。
const keysOf = (value: object) => Object.keys(value).sort()

// #237: fixture は uat の tag_problems の案件の写しで実行した `doberman patrol --all --json` の終了の知らせと、uat-dummy の
// `doberman context-proposal --status` の実際の出力（LLM は呼ばれない）。
describe("索引の作り直しの helper（Issue #335）", () => {
  // `doggies doberman patrol --index --json` の実際の出力の形（fixture: tag_problems）。件数の欄は省いてある。
  const index = (target: string, over: object = {}) => ({ target, path: `.doggies/index/${target}/ALL_INDEX.md`, outcome: "written", reason: null, listed: 1, failed: false, ...over })
  const run = () => runDobermanRebuildIndexes({ repoRoot: "/repo", projectDir: "/project" })

  it("AC-1: patrol --index を 1 回だけ起動し、議事録・作業・ルーチン・データの結果を受け取る。旧動詞も対象別の反復も無い", async () => {
    emits(envelope("patrol_index_completed", { indexes: ["minutes", "work", "routine", "data"].map(target => index(target)) }))
    expect((await run()).map(item => [item.target, item.outcome, item.failed])).toEqual([
      ["minutes", "written", false], ["work", "written", false], ["routine", "written", false], ["data", "written", false],
    ])
    expect(spawnMock.mock.calls.map(call => call[0].args)).toEqual([["doberman", "patrol", "--index", "--json", "--", "/project"]])
  })

  it("AC-1: 作り直せなかった索引があっても（level は error・終了コード 1）、成功した索引の結果と一緒に返る", async () => {
    emits(envelope("patrol_index_completed", { indexes: [
      index("minutes"), index("work", { outcome: "reissue_failed", reason: "tag_id_reissue_failed", listed: 0, failed: true }), index("routine", { outcome: "unchanged" }), index("data"),
    ] }, "error"))
    const results = await run()
    expect(results.filter(item => item.failed)).toMatchObject([{ target: "work", outcome: "reissue_failed", reason: "tag_id_reissue_failed" }])
    expect(results.filter(item => !item.failed).map(item => item.target)).toEqual(["minutes", "routine", "data"])
  })

  it("AC-1: CLI が結果を返さずに終わる・エラーを返す・起動できないときは reject し、索引ごとの失敗と区別できる", async () => {
    emits()
    await expect(run()).rejects.toThrow("closed without emitting a result")
    emits(envelope("error", { message: "not a project" }, "error"))
    await expect(run()).rejects.toThrow("not a project")
    spawnMock.mockRejectedValue(new Error("spawn failed"))
    await expect(run()).rejects.toThrow("spawn failed")
  })
})

describe("整備では直らない問題と整備欄の読み取りの実際の出力を型どおりに読む（#237）", () => {
  const [completedLine, contextStatusLine] = contextStatusOutput.trim().split("\n").map(line => JSON.parse(line) as DoggiesEnvelope)
  const PROBLEM_KEYS: Record<keyof DobermanTagProblems, true> = {
    unreadable: true, duplicates: true, duplicates_total: true, broken_links: true, broken_links_total: true,
  }

  it("一括整備の記録の対象ごとの problems が型の欄と一致し、一覧の要素も型の形をしている", async () => {
    expect([completedLine.event, contextStatusLine.event]).toEqual(["patrol_all_completed", "context_proposal_status"])
    emits(completedLine)
    const onResult = vi.fn<(result: DobermanPatrolAllResult) => void>()
    const onClose = vi.fn()
    runDobermanAutoPatrol({ repoRoot: "/repo", projectDir: "/project", manual: true, onResult, onClose, onError: vi.fn() })
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled())
    const run = onResult.mock.calls[0][0].run!
    for (const entry of Object.values(run.targets)) expect(keysOf(entry!.problems!)).toEqual(keysOf(PROBLEM_KEYS))
    const work = run.targets.work!.problems!
    const duplicate: DobermanDuplicateId = work.duplicates![0]
    expect(keysOf(duplicate)).toEqual(["id", "paths"])
    expect(duplicate.paths).toEqual(["3_Work/20261202_1000_元/", "3_Work/20261202_1000_写し/"])
    const broken: DobermanBrokenLink = work.broken_links![0]
    expect(keysOf(broken)).toEqual(["field", "path", "target"])
    expect(broken.field).toBe("routine")
    expect([work.duplicates_total, work.broken_links_total]).toEqual([1, 1])
  })

  it("提案の照会は字数と返事待ちだけを返す", async () => {
    emits(contextStatusLine)
    const contextStatus: DobermanContextStatus = await runDobermanContextStatus({ repoRoot: "/repo", projectDir: "/project" })
    expect(keysOf(contextStatus)).toEqual(["key_context", "waiting"])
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
    state: true, reason: true, batches: true, processed: true, written: true, failed: true, remaining: true, problems: true,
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
    expect(completed).toMatchObject({ outcome: "unfinished", reason: "failures_left" })
    expect(completed && "checkedAt" in completed).toBe(false)  // 確認日時は CLI の RunLog だけ（#248）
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

  it("AC-2: 自動整備の知らせは記録だけを運び、次に開いたときの last と同じになる（確認日時は持たない、#248）", async () => {
    const completed = await finishWith(envelope("patrol_all_completed", run()), false)
    expect(completed).toEqual({ outcome: "done", reason: null, run: run() })
    expect((await due({ due: false, reason: "not_yet", last: run() })).last).toEqual(completed?.run)
  })

  it("AC-1: 調べ直さなかった到達（recently_checked）でも前回の結果が取れ、今回の判定と前回の実行が混ざらない", async () => {
    const opened = await due({ due: false, reason: "recently_checked", last: run() })
    expect(opened).toEqual({ due: false, reason: "recently_checked", last: run() })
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
    expect(await due({ due: false, reason: "running", last: running })).toEqual({ due: false, reason: "running", last: running })
    const unfinished = run({ outcome: "unfinished", reason: "provider_limit", targets: { minutes: { state: "halted", batches: 1, processed: 1, written: 0, failed: 1, remaining: 4 } } })
    expect((await due({ due: true, reason: "resume", last: unfinished })).last).toEqual(unfinished)
    const stopped = run({ outcome: "stopped_by_user", reason: "user_stop", stopped_at: "2026-12-15T09:03:00+09:00", finished_at: "2026-12-15T09:03:00+09:00" })
    expect((await due({ due: false, reason: "stopped_today", last: stopped })).last).toEqual(stopped)
  })

  it("AC-4: 競合や時期でないため始めなかった知らせは実行の記録なしとし、始めなかった理由を保持する", async () => {
    const skipped = await finishWith(envelope("patrol_all_completed", { outcome: "done", reason: "running" }))
    expect(skipped).toEqual({ outcome: "done", reason: "running", run: null })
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
