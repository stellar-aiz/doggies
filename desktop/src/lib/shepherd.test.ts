// runShepherdListen が組み立てる CLI 引数を検証する。会議中の助言の `--advice` は #3185 で CLI から
// 無くなったので渡さない（渡すと CLI が未知のオプションとして断る）。
// #1732: 同じ経路で聴取言語が `--lang` として渡ることも検証する（UI の言語トグル → 英語聴取）。
// spawnDoggies（Tauri subprocess）をモックし、渡される args だけを観測する。
import { afterEach, describe, expect, it, vi } from "vitest"

const { spawnDoggiesMock, invokeMock } = vi.hoisted(() => ({
  invokeMock: vi.fn<(command: string, args?: unknown) => Promise<void>>(async () => {}),
  spawnDoggiesMock: vi.fn(async () => ({
    terminate: vi.fn(async () => {}),
    kill: vi.fn(async () => {}),
  })),
}))

vi.mock("./doggies", () => ({ spawnDoggies: spawnDoggiesMock }))
vi.mock("@tauri-apps/api/core", () => ({ invoke: invokeMock }))
vi.mock("./project-settings", () => ({ getProjectSetting: vi.fn(async () => null) }))
// project-files は @tauri-apps/api を引き込むため、import 解決を軽くするだけの目的でモックする。
vi.mock("./project-files", () => ({ readProjectFile: vi.fn() }))

import { FORCE_STOP_GRACE_MS, runRegenerateMinutes, runShepherdListen, type RunShepherdListenOptions } from "./shepherd"
import type { SpawnDoggiesOptions } from "./doggies"

const flush = async () => { await Promise.resolve(); await Promise.resolve() }

const base: Pick<RunShepherdListenOptions, "repoRoot" | "projectDir" | "onEvent"> = {
  repoRoot: "/repo",
  projectDir: "/proj/a",
  onEvent: () => {},
}

const optionsOf = (index = 0): SpawnDoggiesOptions => {
  const call = spawnDoggiesMock.mock.calls[index] as unknown as [SpawnDoggiesOptions] | undefined
  if (!call) throw new Error("spawnDoggies was not called")
  return call[0]
}

const argsOf = (): string[] => optionsOf().args

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe("runShepherdListen の起動引数", () => {
  it("LLM実行にClaude capabilityだけを明示する（#2181）", async () => {
    runShepherdListen(base)
    await flush()
    expect(optionsOf().secretCapabilities).toEqual(["claude"])
  })

  it("#3185: listen でも join でも --advice を渡さない（CLI から無くなった）", async () => {
    runShepherdListen(base)
    await flush()
    expect(argsOf()).not.toContain("--advice")
    spawnDoggiesMock.mockClear()

    runShepherdListen({ ...base, joinUrl: "https://example.com/meet" })
    await flush()
    expect(argsOf()).not.toContain("--advice")
  })
})

describe("runShepherdListen の聴取言語配線（#1732）", () => {
  it("#1732 AC-2: listen 経路で language=en のとき --lang en を `--` より前に含む", async () => {
    runShepherdListen({ ...base, language: "en" })
    await flush()
    const args = argsOf()
    expect(args).toEqual(["shepherd", "listen", "--backend", "claude", "--json", "--backyard-chat", "--lang", "en", "--", "/proj/a"])
    // --lang は option なので必ず `--` より前。projectDir は従来どおり `--` の後ろ。
    expect(args.indexOf("--lang")).toBeLessThan(args.indexOf("--"))
  })

  it("#1732 AC-3: join 経路で language=en のとき --lang en を含み、--dir / -- URL の構造が壊れない", async () => {
    runShepherdListen({ ...base, joinUrl: "https://example.com/meet", language: "en" })
    await flush()
    expect(argsOf()).toEqual([
      "shepherd",
      "join",
      "--backend",
      "claude",
      "--json",
      "--backyard-chat",
      "--lang",
      "en",
      "--dir",
      "/proj/a",
      "--",
      "https://example.com/meet",
    ])
  })

  it("#1732 AC-4: language 未指定のときは CLI 既定と同値の --lang ja を明示で渡す", async () => {
    runShepherdListen({ ...base })
    await flush()
    expect(argsOf()).toEqual(["shepherd", "listen", "--backend", "claude", "--json", "--backyard-chat", "--lang", "ja", "--", "/proj/a"])
    spawnDoggiesMock.mockClear()

    // join でも順序（--backyard-chat → --lang → --dir → `--`）が保たれる。
    runShepherdListen({ ...base, joinUrl: "https://example.com/meet" })
    await flush()
    expect(argsOf()).toEqual([
      "shepherd",
      "join",
      "--backend",
      "claude",
      "--json",
      "--backyard-chat",
      "--lang",
      "ja",
      "--dir",
      "/proj/a",
      "--",
      "https://example.com/meet",
    ])
  })
})

/** listen を起動して listen_started（session_ts 確定）まで進めた状態を作る。 */
const startListenRun = async () => {
  vi.useFakeTimers()
  const terminate = vi.fn(async () => {})
  const kill = vi.fn(async () => {})
  spawnDoggiesMock
    .mockResolvedValueOnce({ terminate, kill })
    .mockResolvedValueOnce({ terminate: vi.fn(async () => {}), kill: vi.fn(async () => {}) })

  const run = runShepherdListen(base)
  await flush()
  await Promise.resolve()
  const listenCall = optionsOf()
  listenCall.onEvent({
    event: "listen_started",
    ts: "2026-08-11T00:00:00",
    level: "info",
    stage: null,
    payload: { project_name: "ProjA", session_ts: "20260811-000000" },
  })
  return { run, listenCall, terminate, kill }
}

const postMeetingStarted = {
  event: "post_meeting_started",
  ts: "2026-08-11T00:00:08",
  level: "info",
  stage: null,
  payload: { steps: ["minutes"] },
} as Parameters<SpawnDoggiesOptions["onEvent"]>[0]

describe("runShepherdListen の graceful 停止（#1699 / #1728）", () => {
  it("AC-4: stop() は停止センチネルだけを送り、時間が経っても terminate / kill を撃たない", async () => {
    const { run, terminate, kill } = await startListenRun()

    run.stop()

    expect(spawnDoggiesMock).toHaveBeenCalledTimes(2)
    expect(optionsOf(1).args).toEqual([
      "shepherd",
      "stop",
      "--session-ts",
      "20260811-000000",
      "--",
      "/proj/a",
    ])

    // 停止要求から自然終了までの区間（音声を畳む → worker teardown → 議事録生成）は所要時間に
    // 上限が無い。旧実装は 10 秒 / 20 秒でこの区間の host を撃っていた（#1728）。
    await vi.advanceTimersByTimeAsync(600_000)
    expect(terminate).not.toHaveBeenCalled()
    expect(kill).not.toHaveBeenCalled()
  })

  it("AC-4: post-meeting（議事録生成）へ入ってからも撃たない", async () => {
    const { run, listenCall, terminate, kill } = await startListenRun()
    run.stop()

    // センチネルが受理され、音声を畳んで post-meeting へ入る（実機では停止から数秒後）。
    await vi.advanceTimersByTimeAsync(8_000)
    listenCall.onEvent(postMeetingStarted)

    await vi.advanceTimersByTimeAsync(600_000)
    expect(terminate).not.toHaveBeenCalled()
    expect(kill).not.toHaveBeenCalled()
  })

  it("AC-4: 二重の停止要求でもセンチネルは 1 回だけ送る", async () => {
    const { run } = await startListenRun()
    run.stop()
    run.stop()
    expect(spawnDoggiesMock).toHaveBeenCalledTimes(2)
  })

  it("AC-5: kill()（ユーザーの強制終了）は録音中なら即座に効く", async () => {
    const { run, kill } = await startListenRun()
    run.kill()
    await Promise.resolve()
    expect(kill).toHaveBeenCalledTimes(1)
    expect(spawnDoggiesMock).toHaveBeenCalledTimes(1) // 中断要求は出さない
  })

  it("#2892 AC-6: 会議後処理中の強制終了は、まず中断を要求し、猶予内に終われば kill しない", async () => {
    const { run, listenCall, kill } = await startListenRun()
    run.stop()
    listenCall.onEvent(postMeetingStarted)
    await vi.advanceTimersByTimeAsync(600_000)

    run.kill()
    expect(optionsOf(2).args).toEqual(["shepherd", "abort", "--session-ts", "20260811-000000", "--", "/proj/a"])
    await vi.advanceTimersByTimeAsync(3_000)
    listenCall.onClose?.({ code: 1, signal: null })
    await vi.advanceTimersByTimeAsync(FORCE_STOP_GRACE_MS)
    expect(kill).not.toHaveBeenCalled()
  })

  it("#2892 AC-6: 猶予内に終わらなければ従来どおり kill する", async () => {
    const { run, listenCall, kill } = await startListenRun()
    listenCall.onEvent(postMeetingStarted)

    run.kill()
    await vi.advanceTimersByTimeAsync(FORCE_STOP_GRACE_MS - 1)
    expect(kill).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(kill).toHaveBeenCalledTimes(1)
  })

  it("AC-5: session_ts 確定前の停止はセンチネルを書けないので terminate へ降格する", async () => {
    vi.useFakeTimers()
    const terminate = vi.fn(async () => {})
    const kill = vi.fn(async () => {})
    spawnDoggiesMock.mockResolvedValueOnce({ terminate, kill })

    // listen_started を受け取る前（＝録音も議事録生成も始まっていない区間）に停止する。
    const run = runShepherdListen(base)
    await flush()
    await Promise.resolve()
    run.stop()
    await Promise.resolve()

    expect(terminate).toHaveBeenCalledTimes(1)
    // `shepherd stop` は spawn しない（セッション ID が無い）。
    expect(spawnDoggiesMock).toHaveBeenCalledTimes(1)
  })
})


it("#2005: sends private question through stdin and rejects a stopped session", async () => {
  const run = runShepherdListen({ ...base })
  await flush()
  optionsOf().onEvent({ event: "listen_started", ts: "now", level: "info", stage: null, payload: { project_name: "A", session_ts: "meeting" } })
  const promise = run.chat!("質問\n続き")
  expect(optionsOf(1).args).toEqual(["shepherd", "chat", "--session-ts", "meeting", "--", "/proj/a"])
  expect(optionsOf(1).stdinLine).toBe(JSON.stringify({ question: "質問\n続き" }))
  optionsOf(1).onClose!({ code: 0, signal: null })
  await promise
  run.stop()
  await expect(run.chat!("next")).rejects.toThrow()
})

describe('#2414 listen lifecycle correlation', () => {
  it('records session, reasons and close status without project or question content', async () => {
    // Existing mocks do not create native IPC; observe a dedicated diagnostic writer.
    const log = vi.spyOn(await import('./app-log'), 'recordAppDiagnostic').mockImplementation(() => {})
    const onClose = vi.fn()
    const run = runShepherdListen({ ...base, onClose })
    await flush()
    await Promise.resolve()
    optionsOf().onEvent({ event: 'listen_started', payload: { session_ts: '20261009-090343' } } as Parameters<SpawnDoggiesOptions['onEvent']>[0])
    run.stop('stop_and_start')
    run.kill('force_button')
    optionsOf().onClose?.({ code: null, signal: 9 })
    expect(onClose).toHaveBeenCalledWith({ code: null, signal: 9 })
    const logs = log.mock.calls.map(([record]) => record)
    expect(logs.filter((r) => r.event !== 'shepherd_backend').map((r) => r.event)).toEqual(['listen_session', 'listen_stop', 'listen_kill', 'child_close'])
    expect(new Set(logs.filter((r) => r.event !== 'shepherd_backend').map((r) => r.child_id)).size).toBe(1)
    expect(logs.find((r) => r.event === 'listen_stop')?.reason).toBe('stop_and_start')
    expect(logs.find((r) => r.event === 'listen_kill')?.reason).toBe('force_button')
    expect(logs.find((r) => r.event === 'child_close')?.signal).toBe(9)
    expect(JSON.stringify(logs)).not.toContain('/proj/a')
    log.mockRestore()
  })
})

describe('#2873 アプリ終了時の停止要求のための台帳登録', () => {
  const started = (session_ts = '20261029-150043') =>
    optionsOf().onEvent({ event: 'listen_started', payload: { session_ts } } as Parameters<SpawnDoggiesOptions['onEvent']>[0])
  const calls = (command: string) => invokeMock.mock.calls.filter(([name]) => name === command)

  it('AC-4: listen_started でプロジェクトとセッションを登録する', async () => {
    runShepherdListen(base)
    await flush()
    expect(calls('register_listen_session')).toHaveLength(0)
    started()
    expect(calls('register_listen_session')).toEqual([
      ['register_listen_session', { childId: expect.any(String), projectDir: '/proj/a', sessionTs: '20261029-150043' }],
    ])
  })

  it('AC-5: 停止ボタン（stop）の時点では解除せず、子プロセスの終了で解除する', async () => {
    const run = runShepherdListen(base)
    await flush()
    started()
    run.stop('end_button')
    expect(calls('unregister_listen_session')).toHaveLength(0)
    optionsOf().onClose?.({ code: 0, signal: null })
    const [[, registered]] = calls('register_listen_session') as unknown as [[string, { childId: string }]]
    expect(calls('unregister_listen_session')).toEqual([['unregister_listen_session', { childId: registered.childId }]])
  })

  it('セッション確定前に終わった子は登録していないので解除も呼ばない', async () => {
    runShepherdListen(base)
    await flush()
    optionsOf().onClose?.({ code: 1, signal: null })
    expect(calls("register_listen_session")).toHaveLength(0)
    expect(calls("unregister_listen_session")).toHaveLength(0)
  })

  it('登録に失敗しても録音は止めず、失敗を診断に残す', async () => {
    const log = vi.spyOn(await import('./app-log'), 'recordAppDiagnostic').mockImplementation(() => {})
    invokeMock.mockRejectedValueOnce(new Error('ipc down'))
    runShepherdListen(base)
    await flush()
    started()
    await flush()
    expect(log.mock.calls.map(([r]) => r.event)).toContain('child_error')
    log.mockRestore()
  })
})

describe("#2892 議事録の作り直しの中止", () => {
  it("AC-6: 中止はまず中断を要求し、猶予内に終わらなければ kill する", async () => {
    vi.useFakeTimers()
    const kill = vi.fn(async () => {})
    spawnDoggiesMock.mockResolvedValueOnce({ terminate: vi.fn(async () => {}), kill })
    const run = runRegenerateMinutes({ repoRoot: "/repo", projectDir: "/proj/a", sessionTs: "20261030-110922", onEvent: () => {} })
    await vi.waitFor(() => expect(spawnDoggiesMock).toHaveBeenCalledTimes(1))
    await flush()

    run.cancel()
    expect(optionsOf(1).args).toEqual(["shepherd", "abort", "--session-ts", "20261030-110922", "--", "/proj/a"])
    await vi.advanceTimersByTimeAsync(FORCE_STOP_GRACE_MS)
    expect(kill).toHaveBeenCalledTimes(1)
  })
})

it("Windows の listen のみ機器を指定し、切替は該当する音源だけに送る", async () => {
  vi.stubEnv("TAURI_ENV_PLATFORM", "windows")
  const writeJson = vi.fn(async () => {})
  try {
    const handle = { kill: vi.fn(), terminate: vi.fn(), writeJson }
    spawnDoggiesMock.mockResolvedValueOnce(handle)
    const options = { ...base, audioSelection: { onsite: "A", remote: "B" } }
    const run = runShepherdListen(options)
    await flush()
    await flush()
    expect(argsOf().slice(-7)).toEqual(["--audio-control", "--microphone-id", "A", "--playback-id", "B", "--", "/proj/a"])
    await run.selectAudio!("remote", "C")
    await run.selectAudio!("onsite", null)
    expect(writeJson.mock.calls).toEqual([[{ source: "remote", device_id: "C" }], [{ source: "onsite", device_id: null }]])
    spawnDoggiesMock.mockClear()
    const join = runShepherdListen({ ...options, joinUrl: "https://example.com/meet" })
    await flush()
    expect(argsOf()).not.toContain("--audio-control")
    expect(argsOf()).not.toContain("--microphone-id")
    expect(join.selectAudio).toBeUndefined()
  } finally { vi.unstubAllEnvs() }
})
