// @vitest-environment jsdom
// listen セッションの close 時遷移（#1699）。起動失敗（error イベント後にプロセス終了）が
// - セッションごと破棄されず、errorMsg を保ったまま終端状態（failed + processExited）へ遷移する
// - エラー無しで live のまま終了した（transcript 空で post スキップ）従来経路は破棄のまま
// - 議事録を受け取った post セッションは processExited だけ立つ
// - 議事録もエラーも無いまま終了した post セッションは失敗終端へ移り「議事録生成中」が消える（#1728）
// ことを検証する。プロセス本体（runShepherdListen）はモックし、wire イベントを直接注入する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { ListenSessionProvider } from "./listen-session-provider"
import { useListenSession } from "@/hooks/useListenSession"
import { runAudioCheck, type AudioCheck } from "@/lib/shepherd-audio"
import type { DoggiesEnvelope } from "@/lib/doggies"
import type { RunShepherdListenOptions } from "@/lib/shepherd"

type CapturedRun = { options: RunShepherdListenOptions; stop: ReturnType<typeof vi.fn>; kill: ReturnType<typeof vi.fn> }
// options は直近の起動。runs は起動した順のすべて（同じプロジェクトで 2 本走る #3474 の検証用）。
vi.mock("@/lib/shepherd-audio", () => ({ runAudioCheck: vi.fn() }))
const captured: { options: RunShepherdListenOptions | null; runs: CapturedRun[] } = { options: null, runs: [] }
vi.mock("@/lib/shepherd", () => ({
  runShepherdListen: (options: RunShepherdListenOptions) => {
    captured.options = options
    const run = { stop: vi.fn(), kill: vi.fn(), chat: vi.fn(async () => {}) }
    captured.runs.push({ options, stop: run.stop, kill: run.kill })
    return run
  },
}))

afterEach(() => {
  cleanup()
  captured.options = null
  captured.runs = []
})

const wrapper = ({ children }: { children: ReactNode }) => <ListenSessionProvider>{children}</ListenSessionProvider>

const startOptions = { repoRoot: "/repo", projectDir: "/proj/a", projectName: "ProjA" }

const errorEnvelope = {
  event: "error",
  ts: "2026-08-10T13:23:06",
  level: "error",
  stage: null,
  payload: { message: "NotImplementedError" },
} as DoggiesEnvelope

const postMeetingStartedEnvelope = {
  event: "post_meeting_started",
  ts: "2026-08-10T13:23:06",
  level: "info",
  stage: null,
  payload: {},
} as DoggiesEnvelope

const minutesWrittenEnvelope = {
  event: "minutes_written",
  ts: "2026-08-10T13:25:12",
  level: "info",
  stage: null,
  payload: { minutes_path: "1_Communication/Minutes/20260812.md", text: "## 議事録" },
} as DoggiesEnvelope

const stepFailedEnvelope = (step: string, error: string) =>
  ({
    event: "post_meeting_step_failed",
    ts: "2026-08-10T13:24:30",
    level: "warn",
    stage: null,
    payload: { step, error },
  }) as DoggiesEnvelope

it('音源別入力を保持し、後処理の段階へ進む', () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object) => captured.options!.onEvent({
    event: kind, payload, ts: 'now', level: 'info', stage: null,
  } as DoggiesEnvelope)
  act(() => event('listen_started', { project_name: 'ProjA', session_ts: '20261019-120000' }))
  act(() => event('audio_input_status', { source: 'onsite', state: 'active' }))
  act(() => event('audio_input_status', { source: 'remote', state: 'silent' }))
  expect(result.current.sessions['listen-1'].audioInputs).toEqual({ onsite: 'active', remote: 'silent' })
  act(() => event('post_meeting_started', { steps: ['minutes'] }))
  expect(result.current.sessions['listen-1'].postStep).toBe('recording')
  act(() => event('post_meeting_progress', { step: 'transcription' }))
  expect(result.current.sessions['listen-1'].postStep).toBe('transcription')
  act(() => event('post_meeting_progress', { step: 'minutes' }))
  expect(result.current.sessions['listen-1'].postStep).toBe('minutes')
})

it('会議後の文字起こしの区間ごとの進み具合を保持する（#2954）', () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (name: string, payload: unknown) =>
    captured.options!.onEvent({ event: name, payload, ts: 'now', level: 'info', stage: null } as DoggiesEnvelope)
  act(() => event('post_meeting_started', { steps: ['minutes'] }))
  act(() => event('post_meeting_progress', { step: 'transcription' }))
  expect(result.current.sessions['listen-1'].postProgress).toBeUndefined()
  const progress = { done: 3, total: 270, audio_position_s: 60, audio_total_s: 5400, seconds_per_audio_second: 1.5, eta_s: 8010 }
  act(() => event('post_meeting_progress', { step: 'transcription', ...progress }))
  expect(result.current.sessions['listen-1'].postStep).toBe('transcription')
  expect(result.current.sessions['listen-1'].postProgress).toEqual(progress)
})

it('#2570 収音失敗は理由を保持し、後続の info で消えない', () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object, level = 'info') => captured.options!.onEvent({
    event: kind, payload, ts: 'now', level, stage: null,
  } as DoggiesEnvelope)
  act(() => event('audio_capture_failed', { source: 'remote', reason: '[systap] error: X', at_startup: true }, 'error'))
  act(() => event('info', { message: 'audio source: ready' }))
  act(() => event('audio_input_status', { source: 'onsite', state: 'active' }))
  const session = result.current.sessions['listen-1']
  expect(session.audioFailures).toEqual({ remote: '[systap] error: X' })
  expect(session.audioInputs?.remote).toBe('failed')
  expect(session.errorMsg).toBeNull()
  expect(session.phase).toBe('live')
})

it("#45 録っている対象を音源ごとに持ち、届いていないことはその音源の入力状態にして、入力が届いたら上書きする", () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object, level = 'info') => captured.options!.onEvent({
    event: kind, payload, ts: 'now', level, stage: null,
  } as DoggiesEnvelope)
  act(() => event('audio_capture_target', { source: 'remote', mode: 'device', name: 'LG ULTRAWIDE' }))
  act(() => event('remote_audio_missing', { source: 'remote', mode: 'device', name: 'LG ULTRAWIDE', silent_for_s: 31 }, 'warning'))
  let session = result.current.sessions['listen-1']
  expect(session.audioTargets).toEqual({ remote: { mode: 'device', name: 'LG ULTRAWIDE' } })
  expect(session.audioInputs?.remote).toBe('missing')
  act(() => event('audio_input_status', { source: 'onsite', state: 'active' }))
  expect(result.current.sessions['listen-1'].audioInputs?.remote).toBe('missing')
  act(() => event('audio_input_status', { source: 'remote', state: 'silent' }))
  session = result.current.sessions['listen-1']
  expect(session.audioInputs?.remote).toBe('silent')
  expect(session.audioTargets).toEqual({ remote: { mode: 'device', name: 'LG ULTRAWIDE' } })
  // 取得失敗は終端状態。その後に「届いていない」が来ても書き換えない。
  act(() => event('audio_capture_failed', { source: 'remote', reason: 'boom', at_startup: false }, 'error'))
  act(() => event('remote_audio_missing', { source: 'remote', mode: 'device', name: 'LG ULTRAWIDE', silent_for_s: 31 }, 'warning'))
  expect(result.current.sessions['listen-1'].audioInputs?.remote).toBe('failed')
})

it("#345 両方の無音の案内は後続の info で消えず、どれかの音源に音が戻ったら下がる", () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object, level = 'info') => captured.options!.onEvent({
    event: kind, payload, ts: 'now', level, stage: null,
  } as DoggiesEnvelope)
  act(() => event('audio_inputs_silent', { silent_for_s: 60 }, 'warning'))
  act(() => event('info', { message: 'audio source: ready' }))
  act(() => event('audio_input_status', { source: 'onsite', state: 'silent' }))
  expect(result.current.sessions['listen-1'].audioInputsSilent).toBe(true)
  act(() => event('audio_input_status', { source: 'remote', state: 'active' }))
  expect(result.current.sessions['listen-1'].audioInputsSilent).toBe(false)
})

describe("ListenSessionProvider handleClose", () => {
  it.each([{ code: 7, signal: null }, { code: null, signal: 9 }, { code: null, signal: null }])(
    "#2414 abnormal/unknown close %j retains a failed session even without an error event", (close) => {
      const { result } = renderHook(() => useListenSession(), { wrapper })
      act(() => result.current.start(startOptions))
      act(() => captured.options!.onClose?.(close))
      expect(result.current.sessions["listen-1"].phase).toBe("failed")
      expect(result.current.sessions["listen-1"].errorMsg).toEqual({ key: "聴取が途中で終了しました。保存された録音とアプリログを確認してください。" })
      expect(result.current.liveSession).toBeNull()
    }
  )
  it("起動失敗（errorMsg あり）の live セッションは破棄せず終端状態へ遷移する", () => {
    const { result } = renderHook(() => useListenSession(), { wrapper })
    act(() => result.current.start(startOptions))
    act(() => {
      captured.options!.onEvent(errorEnvelope)
      captured.options!.onClose?.({ code: 1, signal: null })
    })

    const session = result.current.sessions["listen-1"]
    expect(session).toBeDefined()
    expect(session.errorMsg).toBe("NotImplementedError")
    expect(session.phase).toBe("failed") // live を抜ける = ElapsedClock が止まる
    expect(session.processExited).toBe(true) // 「スタンバイに戻る」が押せる
    expect(result.current.liveSession).toBeNull()
    expect(result.current.generatingSessions).toHaveLength(0) // 生成中とは区別される
  })

  it("エラー無しで live のまま終了したセッションは従来どおり破棄する", () => {
    const { result } = renderHook(() => useListenSession(), { wrapper })
    act(() => result.current.start(startOptions))
    act(() => captured.options!.onClose?.({ code: 0, signal: null }))

    expect(result.current.sessions["listen-1"]).toBeUndefined()
  })

  it("議事録を受け取った post セッションは processExited だけ立てて画面を維持する", () => {
    const { result } = renderHook(() => useListenSession(), { wrapper })
    act(() => result.current.start(startOptions))
    act(() => {
      captured.options!.onEvent(postMeetingStartedEnvelope)
      captured.options!.onEvent(minutesWrittenEnvelope)
      captured.options!.onClose?.({ code: 0, signal: null })
    })

    const session = result.current.sessions["listen-1"]
    expect(session.phase).toBe("post")
    expect(session.processExited).toBe(true)
    expect(session.errorMsg).toBeNull()
    expect(session.minutes?.path).toBe("1_Communication/Minutes/20260812.md")
  })

  it("AC-7 (#1728): 議事録もエラーも無いまま終了した post セッションは失敗終端へ移し「生成中」を止める", () => {
    const { result } = renderHook(() => useListenSession(), { wrapper })
    act(() => result.current.start(startOptions))
    act(() => captured.options!.onEvent(postMeetingStartedEnvelope))
    // プロセス生存中は「議事録生成中」で正しい。
    expect(result.current.generatingSessions).toHaveLength(1)

    // SIGTERM で即死した host（#1728 の実機事象）。
    act(() => captured.options!.onClose?.({ code: null, signal: 15 }))

    const session = result.current.sessions["listen-1"]
    expect(session.phase).toBe("failed") // 「スタンバイに戻る」で畳める終端
    expect(session.processExited).toBe(true)
    expect(session.errorMsg).not.toBeNull()
    expect(result.current.generatingSessions).toHaveLength(0) // 永久「生成中」が消える
  })
})

// post_meeting_step_failed（#2204）: pdf（#2042）/ slack（#2072）の成果物ステップが soft-fail
// しても議事録の完了表示（minutes_written による phase 遷移）は変えず、warnings に積むだけで
// あることを検証する。
describe("ListenSessionProvider post_meeting_step_failed", () => {
  it("AC-1: step=slack の失敗後に minutes_written が来ても完了状態になり、warn が 1 件積まれる", () => {
    const { result } = renderHook(() => useListenSession(), { wrapper })
    act(() => result.current.start(startOptions))
    act(() => {
      captured.options!.onEvent(postMeetingStartedEnvelope)
      captured.options!.onEvent(stepFailedEnvelope("slack", "channel_not_found"))
      captured.options!.onEvent(minutesWrittenEnvelope)
    })

    const session = result.current.sessions["listen-1"]
    expect(session.phase).toBe("post")
    expect(session.minutes?.path).toBe("1_Communication/Minutes/20260812.md") // 完了表示は変わらない
    expect(session.warnings).toEqual([{ step: "slack", error: "channel_not_found" }])
  })

  it("AC-2: step=pdf でも同様に積まれ、未知の step は error 文字列がそのまま入る", () => {
    const { result } = renderHook(() => useListenSession(), { wrapper })
    act(() => result.current.start(startOptions))
    act(() => {
      captured.options!.onEvent(postMeetingStartedEnvelope)
      captured.options!.onEvent(stepFailedEnvelope("pdf", "wkhtmltopdf not found"))
      captured.options!.onEvent(stepFailedEnvelope("mystery", "boom"))
      captured.options!.onEvent(minutesWrittenEnvelope)
    })

    const session = result.current.sessions["listen-1"]
    expect(session.phase).toBe("post")
    expect(session.minutes).not.toBeNull()
    expect(session.warnings).toEqual([
      { step: "pdf", error: "wkhtmltopdf not found" },
      { step: "mystery", error: "boom" },
    ])
  })
})


it("#2005: keeps private chat in meeting state and disables sending after stop", async () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object) => captured.options!.onEvent({ event: kind, payload, ts: "now", level: "info", stage: null } as DoggiesEnvelope)
  act(() => event("chat_available", { available: true, reason: "" }))
  await act(async () => result.current.sendChat!("listen-1", "q"))
  expect(result.current.sessions["listen-1"].chatPending).toBe(true)
  await expect(result.current.sendChat!("listen-1", "double")).rejects.toThrow()
  act(() => { event("chat_message", { text: "q" }); event("chat_reply", { text: "answer" }) })
  expect(result.current.sessions["listen-1"].chatMessages?.map((m) => m.text)).toEqual(["q", "answer"])
  expect(result.current.sessions["listen-1"].transcript).toHaveLength(0)
  act(() => result.current.stop("listen-1"))
  await expect(result.current.sendChat!("listen-1", "stopped")).rejects.toThrow()
})

describe("進捗文の所有者を一つの値で保持する", () => {
  it("固定の起動メッセージから外部の進捗へ移ると、古い翻訳情報が残らない", () => {
    const { result } = renderHook(() => useListenSession(), { wrapper })
    act(() => result.current.start(startOptions))
    expect(result.current.sessions["listen-1"].statusLine).toEqual({ key: "起動中…" })
    act(() => captured.options!.onEvent({
      ...errorEnvelope, event: "info", payload: { message: "起動中…" },
    } as DoggiesEnvelope))
    // 同じ文字列でも wire の原文は descriptor に変換しない。
    expect(result.current.sessions["listen-1"].statusLine).toBe("起動中…")
    act(() => result.current.stop("listen-1"))
    expect(result.current.sessions["listen-1"].statusLine).toEqual({ key: "終了処理中…（議事録を生成します）" })
  })
})

// #3474: 同じプロジェクトで、前の会議の後処理中に次の会議を始める。状態・ハンドル・イベントの宛先は
// 会議ごとに分かれ、前の会議のイベントと終了通知が新しい聴取を書き換えない。
describe("同じプロジェクトで後処理中に次の聴取を始める（#3474）", () => {
  const envelope = (event: string, payload: object) =>
    ({ event, payload, ts: "now", level: "info", stage: null }) as DoggiesEnvelope

  const startSecondDuringPost = () => {
    const hook = renderHook(() => useListenSession(), { wrapper })
    act(() => hook.result.current.start(startOptions))
    const first = captured.runs[0]
    act(() => first.options.onEvent(envelope("listen_started", { project_name: "ProjA", session_ts: "20261125-100000" })))
    act(() => hook.result.current.stop("listen-1"))
    expect(hook.result.current.sessions["listen-1"].backgrounded).toBe(true)
    act(() => first.options.onEvent(envelope("post_meeting_started", { steps: ["minutes"] })))
    act(() => hook.result.current.start(startOptions))
    const second = captured.runs[1]
    act(() => second.options.onEvent(envelope("listen_started", { project_name: "ProjA", session_ts: "20261125-110000" })))
    return { ...hook, first, second }
  }

  it("AC-10: 2 件の状態が別々に保たれ、前の会議のイベントと終了通知が新しい聴取を書き換えない", () => {
    const { result, first } = startSecondDuringPost()
    expect(captured.runs).toHaveLength(2)
    expect(Object.keys(result.current.sessions)).toEqual(["listen-1", "listen-2"])
    expect(result.current.sessions["listen-1"]).toMatchObject({ projectDir: "/proj/a", phase: "post", backgrounded: true, sessionTs: "20261125-100000" })
    expect(result.current.sessions["listen-2"]).toMatchObject({ projectDir: "/proj/a", phase: "live", stopRequested: false, sessionTs: "20261125-110000" })
    expect(result.current.liveSession?.id).toBe("listen-2")

    act(() => {
      first.options.onEvent(envelope("post_meeting_progress", { step: "transcription" }))
      first.options.onEvent(envelope("minutes_written", { minutes_path: "/proj/a/1_Communication/Minutes/m.md", text: "# m" }))
      first.options.onClose?.({ code: 0, signal: null })
    })
    expect(result.current.sessions["listen-1"]).toMatchObject({ phase: "post", postStep: "done", processExited: true })
    expect(result.current.sessions["listen-1"].minutes?.path).toBe("/proj/a/1_Communication/Minutes/m.md")
    const second = result.current.sessions["listen-2"]
    expect(second).toMatchObject({ phase: "live", processExited: false, minutes: null, postStep: "recording" })
    expect(result.current.liveSession?.id).toBe("listen-2")
  })

  it("AC-6: 前の会議だけを強制終了し、聞き取り中の会議は止めない", () => {
    const { result, first, second } = startSecondDuringPost()
    act(() => result.current.kill("listen-1", "force_button"))
    expect(first.kill).toHaveBeenCalledWith("force_button")
    expect(second.kill).not.toHaveBeenCalled()
    expect(second.stop).not.toHaveBeenCalled()
    act(() => first.options.onClose?.({ code: null, signal: 9 }))
    expect(result.current.sessions["listen-1"].phase).toBe("failed")
    expect(result.current.sessions["listen-2"].phase).toBe("live")
    expect(result.current.liveSession?.id).toBe("listen-2")
  })

  it("AC-7: 2 本目も終了すると、2 本の後処理がそれぞれ進む", () => {
    const { result, first, second } = startSecondDuringPost()
    act(() => result.current.stop("listen-2"))
    expect(second.stop).toHaveBeenCalledWith("end_button")
    act(() => second.options.onEvent(envelope("post_meeting_started", { steps: ["minutes"] })))
    expect(result.current.generatingSessions.map((s) => s.id)).toEqual(["listen-1", "listen-2"])
    act(() => second.options.onEvent(envelope("minutes_written", { minutes_path: "/m2.md", text: "2" })))
    act(() => first.options.onEvent(envelope("minutes_written", { minutes_path: "/m1.md", text: "1" })))
    expect(result.current.sessions["listen-1"].minutes?.path).toBe("/m1.md")
    expect(result.current.sessions["listen-2"].minutes?.path).toBe("/m2.md")
  })

  it("AC-9: 聞き取り中の会議があるあいだは次の聴取を起動しない（同時に 1 本）", () => {
    const { result } = startSecondDuringPost()
    act(() => result.current.start({ ...startOptions, projectDir: "/proj/b", projectName: "ProjB" }))
    expect(captured.runs).toHaveLength(2)
    expect(Object.keys(result.current.sessions)).toHaveLength(2)
  })
})

it("入室後は最初の音声が届くまで未受信。無音と信号ありは別々に示す", () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object) => captured.options!.onEvent({
    event: kind, payload, ts: 'now', level: 'info', stage: null,
  } as DoggiesEnvelope)
  const session = () => result.current.sessions["listen-1"]
  act(() => event("join_progress", { phase: "joined", message: "音声は未受信です" }))
  act(() => event("info", { message: "準備完了" }))
  expect(session().joinProgress).toBe("音声は未受信です")
  expect(session().audioInputs?.meeting).toBe("waiting")
  for (const state of ["silent", "active"]) {
    act(() => event("audio_input_status", { source: "meeting", state }))
    expect(session().joinProgress).toBeUndefined()
    expect(session().audioInputs?.meeting).toBe(state)
  }
})

it("マイクの取得先と実収音ピークを個別に保持する", () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object) => captured.options!.onEvent({
    event: kind, payload, ts: "now", level: "info", stage: null,
  } as DoggiesEnvelope)
  act(() => event("audio_capture_target", { source: "onsite", mode: "device", name: "マイク A" }))
  act(() => event("audio_input_status", { source: "onsite", state: "active", peak: 0.38 }))
  act(() => event("audio_input_status", { source: "remote", state: "silent", peak: 0 }))
  const session = result.current.sessions["listen-1"]
  expect(session.audioTargets?.onsite.name).toBe("マイク A")
  expect(session.audioPeaks).toEqual({ onsite: 0.38, remote: 0 })
})

it("確認音が終わるまで、別プロジェクトからも会議を開始しない", async () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  let finish!: (check: AudioCheck) => void
  const pending = new Promise<AudioCheck>(resolve => { finish = resolve })
  vi.mocked(runAudioCheck).mockReturnValueOnce(pending)
  act(() => {
    void result.current.checkAudio!("tone")
    result.current.start({ ...startOptions, projectDir: "/proj/b" })
  })
  expect(result.current.checkingAudio).toBe("tone")
  expect(captured.runs).toHaveLength(0)
  await act(async () => { finish({ devices: [], inputs: {}, errors: {} }); await pending })
  act(() => result.current.start(startOptions))
  expect(captured.runs).toHaveLength(1)
  await expect(result.current.checkAudio!("tone")).rejects.toThrow()
})

it("固定先が切れた後も片側だけを再指定し、実収音まで入力待ちにする", async () => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  const audioSelection = { onsite: "A", remote: "B" }
  act(() => result.current.start({ ...startOptions, audioSelection }))
  expect(captured.options?.audioSelection).toEqual(audioSelection)
  const event = (name: string, payload: object) => captured.options!.onEvent({
    event: name, payload, ts: "now", level: "info", stage: null,
  } as DoggiesEnvelope)
  const live = () => result.current.liveSession!
  act(() => {
    event("audio_input_status", { source: "onsite", state: "active", peak: 0.3 })
    event("audio_capture_target", { source: "remote", mode: "device", name: "ヘッドセット" })
    event("audio_input_status", { source: "remote", state: "active", peak: 0.7 })
    event("audio_capture_failed", { source: "remote", reason: "切断" })
  })
  expect(live().audioInputs?.remote).toBe("failed")
  expect(live().audioTargets?.remote.name).toBe("ヘッドセット")
  expect(live().audioSelection).toEqual(audioSelection)
  act(() => event("audio_device_selected", { source: "remote", device_id: null }))
  expect(live().audioTargets?.remote).toBeUndefined()
  expect(live().audioFailures?.remote).toBeUndefined()
  expect(live().audioPeaks).toEqual({ onsite: 0.3, remote: null })
  expect(live().audioSelection).toEqual({ onsite: "A", remote: null })
  act(() => {
    event("audio_input_status", { source: "remote", state: "waiting" })
    event("audio_capture_target", { source: "remote", mode: "device", name: "内蔵" })
  })
  expect(live().audioInputs).toEqual({ onsite: "active", remote: "waiting" })
  act(() => event("audio_input_status", { source: "remote", state: "active", peak: 0.2 }))
  expect(live().audioInputs?.remote).toBe("active")
  await expect(result.current.checkAudio!("test")).rejects.toThrow()
  vi.mocked(runAudioCheck).mockResolvedValueOnce({ devices: [], inputs: {}, errors: {} })
  await act(async () => { await result.current.checkAudio!("devices") })
  expect(runAudioCheck).toHaveBeenLastCalledWith(expect.any(String), "devices", undefined)
})

it.each(["同名の再生先", "別の再生先"])("自動追従で %s に変わっても前のピークを引き継がない", (name) => {
  const { result } = renderHook(() => useListenSession(), { wrapper })
  act(() => result.current.start(startOptions))
  const event = (kind: string, payload: object) => captured.options!.onEvent({
    event: kind, payload, ts: "now", level: "info", stage: null,
  } as DoggiesEnvelope)
  act(() => {
    event("audio_capture_target", { source: "remote", mode: "device", name: "同名の再生先" })
    event("audio_input_status", { source: "remote", state: "active", peak: 0.6 })
  })
  expect(result.current.liveSession?.audioPeaks?.remote).toBe(0.6)
  act(() => event("audio_capture_target", { source: "remote", mode: "device", name }))
  expect(result.current.liveSession?.audioInputs?.remote).toBe("waiting")
  expect(result.current.liveSession?.audioPeaks?.remote).toBeNull()
  expect(result.current.liveSession?.audioTargets?.remote.name).toBe(name)
})
