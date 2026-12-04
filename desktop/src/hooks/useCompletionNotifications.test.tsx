// @vitest-environment jsdom
import { act, renderHook, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  MAX_ACTIVATIONS, activationOf, isViewed, osStatusMessage, rememberActivation, sendCompletionNotification,
  useCompletionNotifications, useNotificationActivation, useWithdrawViewedNotifications, withdrawViewedNotifications,
  type NotificationReport, type ViewedWork,
} from "./useCompletionNotifications"
import type { AgentRun } from "./useAgentRuns"

const state = vi.hoisted(() => ({
  emit: vi.fn(), listen: vi.fn(), log: vi.fn(), invoke: vi.fn(), isFocused: vi.fn(), onFocusChanged: vi.fn(),
}))
vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => true, invoke: state.invoke }))
vi.mock("@tauri-apps/api/event", () => ({ emit: state.emit, listen: state.listen }))
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({ isFocused: state.isFocused, onFocusChanged: state.onFocusChanged }),
}))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: state.log }))

function run(extra: Partial<AgentRun> = {}): AgentRun {
  return {
    id: "/proj/a::work::s1", projectPath: "/proj/a", projectName: "ProjA", agent: "work",
    detail: "経営会議の論点整理", target: { kind: "thread", chatId: "s1" }, startedAt: 1, status: "finished", finishedAt: 2, ...extra,
  }
}

function report(permission: NotificationReport["permission"], extra: Partial<NotificationReport> = {}): NotificationReport {
  return { stage: "status", permission, fault: "none", ...extra }
}

beforeEach(() => {
  localStorage.clear()
  vi.resetAllMocks()
  state.invoke.mockResolvedValue(report("granted"))
  state.emit.mockResolvedValue(undefined)
  state.listen.mockResolvedValue(() => {})
  state.log.mockResolvedValue(undefined)
  state.isFocused.mockResolvedValue(false)
  state.onFocusChanged.mockResolvedValue(() => {})
})

describe("completion notification preference", () => {
  it.each(["granted", "denied", "unknown"] as const)("initializes the missing Windows sender and saves only a real grant: %s", async (permission) => {
    state.invoke.mockResolvedValueOnce(report("unknown", {
      fault: "native_exception", error_domain: "WindowsHRESULT", error_code: -2147023728, native_operation: "get_setting",
    })).mockResolvedValueOnce(report(permission, { stage: "enable" }))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(true))
    expect(state.invoke).toHaveBeenNthCalledWith(2, "notification_enable")
    expect(view.result.current.enabled).toBe(permission === "granted")
    expect(localStorage.getItem("agent-completion-notifications")).toBe(permission === "granted" ? "true" : null)
  })

  it("does not initialize another native failure", async () => {
    state.invoke.mockResolvedValue(report("unknown", {
      fault: "native_exception", error_domain: "WindowsHRESULT", error_code: -2147023728, native_operation: "create_notifier",
    }))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(true))
    expect(state.invoke).not.toHaveBeenCalledWith("notification_enable")
    expect(view.result.current.enabled).toBe(false)
    expect(osStatusMessage(view.result.current.osReport!)).toContain("doctor")
  })

  it("defaults off and saves an allowed on choice across remounts", async () => {
    const first = renderHook(() => useCompletionNotifications())
    expect(first.result.current.enabled).toBe(false)
    await act(async () => first.result.current.setEnabled(true))
    expect(first.result.current.enabled).toBe(true)
    expect(localStorage.getItem("agent-completion-notifications")).toBe("true")
    expect(state.invoke).toHaveBeenCalledExactlyOnceWith("notification_status")
    expect(state.emit).toHaveBeenCalledWith("agent-completion-notifications-changed", true)
    expect(state.log).toHaveBeenCalledWith({ event: "completion_notification", notification_outcome: "enabled", agent: undefined })
    first.unmount()
    const second = renderHook(() => useCompletionNotifications())
    await waitFor(() => expect(second.result.current.enabled).toBe(true))
  })

  it("keeps the switch off when the OS denies and does not ask again", async () => {
    state.invoke.mockResolvedValue(report("denied"))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(true))
    expect(view.result.current.enabled).toBe(false)
    // The reason is the OS report shown as the status line, not a second alert (#2582).
    expect(view.result.current.osReport?.permission).toBe("denied")
    expect(view.result.current.error).toBeNull()
    expect(localStorage.getItem("agent-completion-notifications")).toBeNull()
    expect(state.invoke).not.toHaveBeenCalledWith("notification_enable")
    expect(state.emit).not.toHaveBeenCalled()
    // Native recorded the denial; the renderer adds no second-hand record.
    expect(state.log).not.toHaveBeenCalled()
  })

  it("asks the OS only while undetermined and stays off until granted", async () => {
    state.invoke.mockImplementation((command: string) => Promise.resolve(
      report(command === "notification_enable" ? "default" : "default", { stage: command === "notification_enable" ? "enable" : "status" }),
    ))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(true))
    expect(view.result.current.enabled).toBe(false)
    expect(view.result.current.osReport?.permission).toBe("default")
    expect(localStorage.getItem("agent-completion-notifications")).toBeNull()
    expect(state.invoke).toHaveBeenCalledWith("notification_enable")
  })

  it("enables after the OS grants the request", async () => {
    state.invoke
      .mockResolvedValueOnce(report("default"))
      .mockResolvedValueOnce(report("granted", { stage: "enable" }))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(true))
    expect(view.result.current.enabled).toBe(true)
    expect(state.invoke).toHaveBeenNthCalledWith(1, "notification_status")
    expect(state.invoke).toHaveBeenNthCalledWith(2, "notification_enable")
  })

  it("rejects an unsupported launch without saving", async () => {
    state.invoke.mockResolvedValue(report("unsupported", { fault: "precondition" }))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(true))
    expect(view.result.current.enabled).toBe(false)
    expect(view.result.current.osReport?.permission).toBe("unsupported")
    expect(localStorage.getItem("agent-completion-notifications")).toBeNull()
    expect(state.invoke).not.toHaveBeenCalledWith("notification_enable")
    expect(state.emit).not.toHaveBeenCalled()
  })

  it("treats a failed IPC as unchecked and records only the fixed word", async () => {
    state.invoke.mockRejectedValue(new Error("secret project path"))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(true))
    expect(view.result.current.enabled).toBe(false)
    expect(view.result.current.osReport?.permission).toBe("unknown")
    expect(state.log).toHaveBeenCalledExactlyOnceWith({ event: "completion_notification", notification_outcome: "ipc_failed", agent: undefined })
    expect(JSON.stringify(state.log.mock.calls)).not.toContain("secret project path")
  })

  it("turning off never touches the OS", async () => {
    localStorage.setItem("agent-completion-notifications", "true")
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.setEnabled(false))
    expect(view.result.current.enabled).toBe(false)
    expect(state.invoke).not.toHaveBeenCalled()
    expect(state.log).toHaveBeenCalledWith({ event: "completion_notification", notification_outcome: "disabled", agent: undefined })
  })
})

describe("settings OS status (#2582)", () => {
  it("checkStatus only queries, never asks, and keeps the result", async () => {
    state.invoke.mockResolvedValue(report("default"))
    const view = renderHook(() => useCompletionNotifications())
    expect(view.result.current.osReport).toBeNull()
    await act(async () => view.result.current.checkStatus())
    expect(view.result.current.osReport).toEqual(report("default"))
    expect(state.invoke).toHaveBeenCalledExactlyOnceWith("notification_status")
    expect(state.log).not.toHaveBeenCalled()
  })

  it("checkStatus turns a failed IPC into an unchecked report and the fixed log word", async () => {
    state.invoke.mockRejectedValue(new Error("secret project path"))
    const view = renderHook(() => useCompletionNotifications())
    await act(async () => view.result.current.checkStatus())
    expect(view.result.current.osReport?.permission).toBe("unknown")
    expect(state.log).toHaveBeenCalledExactlyOnceWith({ event: "completion_notification", notification_outcome: "ipc_failed", agent: undefined })
  })

  it("a late initial query does not overwrite the report from turning on", async () => {
    let answerInitial: (value: NotificationReport) => void = () => {}
    state.invoke
      .mockReturnValueOnce(new Promise<NotificationReport>((resolve) => { answerInitial = resolve }))
      .mockResolvedValueOnce(report("granted"))
    const view = renderHook(() => useCompletionNotifications())
    let initial: Promise<void> = Promise.resolve()
    act(() => { initial = view.result.current.checkStatus() })
    await act(async () => view.result.current.setEnabled(true))
    expect(view.result.current.osReport?.permission).toBe("granted")
    await act(async () => { answerInitial(report("default")); await initial })
    expect(view.result.current.osReport?.permission).toBe("granted")
  })

  it("maps every permission to one status line and never warns for an undetermined OS", () => {
    expect(osStatusMessage(report("default"))).toBe("OSの通知: まだ許可を求めていません（オンにすると確認します）")
    expect(osStatusMessage(report("granted"))).toBe("OSの通知: 許可されています")
    expect(osStatusMessage(report("denied"))).toContain("OSの設定")
    expect(osStatusMessage(report("unsupported"))).toContain("この起動方法")
    expect(osStatusMessage(report("unknown"))).toContain("通知をオンにできませんでした")
  })
})

describe("sendCompletionNotification", () => {
  it("sends the rail's label, the project name and an opaque token, and logs nothing itself", async () => {
    state.invoke.mockResolvedValue(report("granted", { stage: "send", outcome: "accepted" }))
    await sendCompletionNotification(run())
    expect(state.invoke).toHaveBeenCalledExactlyOnceWith("notification_send", {
      agent: "work", title: "経営会議の論点整理", body: "ProjA の作業が終了しました", token: expect.any(String),
    })
    const { token } = state.invoke.mock.calls[0][1]
    expect(token).not.toContain("/proj/a")
    expect(activationOf(token)).toMatchObject({ projectPath: "/proj/a", target: { kind: "thread", chatId: "s1" } })
    // No renderer-side "sent": the accepted/rejected/refused record is native's.
    expect(state.log).not.toHaveBeenCalled()
  })

  it("falls back to the rail's fixed wording for an untitled run", async () => {
    await sendCompletionNotification(run({ agent: "meeting", detail: undefined, activity: "importing-minutes", target: undefined }))
    expect(state.invoke).toHaveBeenCalledWith("notification_send", expect.objectContaining({
      agent: "meeting", title: "外部の記録を議事録化中", body: "ProjA の作業が終了しました",
    }))
  })

  it("records a refused or rejected native outcome nowhere else", async () => {
    state.invoke.mockResolvedValue(report("denied", { stage: "send", outcome: "refused" }))
    await expect(sendCompletionNotification(run({ agent: "dev" }))).resolves.toBeUndefined()
    expect(state.log).not.toHaveBeenCalled()
  })

  it("logs an IPC failure without leaking its text", async () => {
    state.invoke.mockRejectedValue(new Error("secret project path"))
    await expect(sendCompletionNotification(run())).resolves.toBeUndefined()
    expect(state.log).toHaveBeenCalledExactlyOnceWith({ event: "completion_notification", notification_outcome: "ipc_failed", agent: "work" })
    expect(JSON.stringify(state.log.mock.calls)).not.toContain("secret project path")
  })
})

describe("notification activation (#2605)", () => {
  it("keeps the newest MAX_ACTIVATIONS tokens and drops the oldest first", () => {
    const tokens = Array.from({ length: MAX_ACTIVATIONS + 1 }, (_, i) => rememberActivation(run({ id: `run${i}` })))
    expect(activationOf(tokens[0])).toBeUndefined()
    expect(activationOf(tokens[1])?.id).toBe("run1")
    expect(activationOf(tokens.at(-1))?.id).toBe(`run${MAX_ACTIVATIONS}`)
    expect(activationOf(123)).toBeUndefined()
  })

  async function listenAndClick(open: (r: AgentRun) => boolean | "cancelled" | Promise<boolean | "cancelled">, payload: unknown) {
    let handler: ((event: { payload: unknown }) => void) | undefined
    state.listen.mockImplementation((_event: string, h: typeof handler) => { handler = h; return Promise.resolve(() => {}) })
    renderHook(() => useNotificationActivation(open))
    await waitFor(() => expect(handler).toBeDefined())
    expect(state.listen.mock.calls[0][0]).toBe("notification-activated")
    act(() => handler!({ payload }))
  }

  it("opens the run behind the clicked notification, even after older ones", async () => {
    const older = rememberActivation(run({ id: "older", projectPath: "/proj/a", target: { kind: "thread", chatId: "s-old" } }))
    rememberActivation(run({ id: "newer", projectPath: "/proj/b", target: { kind: "thread", chatId: "s-new" } }))
    const open = vi.fn(() => true)
    await listenAndClick(open, older)
    expect(open).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ id: "older", target: { kind: "thread", chatId: "s-old" } }))
    expect(state.log).toHaveBeenCalledExactlyOnceWith({ event: "completion_notification", notification_outcome: "activation_opened", agent: "work" })
  })

  it("#3435: a patrol notification opens the same home destination as its row", async () => {
    const open = vi.fn(() => true)
    const token = rememberActivation(run({ id: "/proj/a::plan::patrol-minutes", agent: "plan", target: { kind: "home" } }))
    await listenAndClick(open, token)
    expect(open).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ agent: "plan", target: { kind: "home" } }))
  })

  it("does not navigate for an unknown token and records only the fixed word", async () => {
    const open = vi.fn(() => true)
    await listenAndClick(open, "never-issued")
    expect(open).not.toHaveBeenCalled()
    expect(state.log).toHaveBeenCalledExactlyOnceWith({ event: "completion_notification", notification_outcome: "activation_unknown", agent: undefined })
  })

  it("records a missing project without the path or title", async () => {
    const token = rememberActivation(run())
    await listenAndClick(() => false, token)
    expect(state.log).toHaveBeenCalledExactlyOnceWith({ event: "completion_notification", notification_outcome: "activation_project_missing", agent: "work" })
    expect(JSON.stringify(state.log.mock.calls)).not.toMatch(/\/proj|論点|"s1"/)
  })

  it("records a cancelled draft confirmation separately from a missing project", async () => {
    const token = rememberActivation(run())
    await listenAndClick(async () => "cancelled" as const, token)
    await act(async () => { await Promise.resolve() })
    expect(state.log).toHaveBeenCalledExactlyOnceWith({
      event: "completion_notification", notification_outcome: "activation_cancelled", agent: "work",
    })
  })
})

describe("withdrawing viewed notifications (#2618)", () => {
  // The token table is module state shared with the tests above, so each case uses its own project.
  let seq = 0
  function project() { return `/proj/seen-${++seq}` }
  function withdrawCalls() { return state.invoke.mock.calls.filter(([command]) => command === "notification_withdraw") }
  function accepted() { return report("granted", { stage: "withdraw", outcome: "accepted" }) }
  async function sent(extra: Partial<AgentRun>) {
    await sendCompletionNotification(run(extra))
    return state.invoke.mock.calls.at(-1)![1].token as string
  }

  it("matches project, dog and thread; a thread-less run matches on project and dog", () => {
    const viewed: ViewedWork = { projectPath: "/p", agent: "work", target: { kind: "thread", chatId: "s1" } }
    expect(isViewed(run({ projectPath: "/p", target: { kind: "thread", chatId: "s1" } }), viewed)).toBe(true)
    expect(isViewed(run({ projectPath: "/p", target: { kind: "thread", chatId: "s2" } }), viewed)).toBe(false)
    expect(isViewed(run({ projectPath: "/q", target: { kind: "thread", chatId: "s1" } }), viewed)).toBe(false)
    expect(isViewed(run({ projectPath: "/p", agent: "plan", target: undefined }), viewed)).toBe(false)
    expect(isViewed(run({ projectPath: "/p", agent: "meeting", target: undefined }), { projectPath: "/p", agent: "meeting" })).toBe(true)
  })

  it("#3435: a patrol is seen only on its dog's home, not in a conversation", () => {
    const patrol = run({ projectPath: "/p", agent: "plan", target: { kind: "home" } })
    expect(isViewed(patrol, { projectPath: "/p", agent: "plan", target: { kind: "home" } })).toBe(true)
    expect(isViewed(patrol, { projectPath: "/p", agent: "plan", target: { kind: "thread", chatId: "s1" } })).toBe(false)
    expect(isViewed(patrol, { projectPath: "/q", agent: "plan", target: { kind: "home" } })).toBe(false)
    expect(isViewed(patrol, { projectPath: "/p", agent: "work", target: { kind: "home" } })).toBe(false)
  })

  it("#2820: a minutes correction is seen only in its own dialog", () => {
    const correction = run({ projectPath: "/p", agent: "meeting", target: {
      kind: "minutes-correction", chatKey: "1_Communication/Minutes/a.md",
    } })
    expect(isViewed(correction, { projectPath: "/p", agent: "meeting" })).toBe(false)
    expect(isViewed(correction, { projectPath: "/p", agent: "meeting", target: {
      kind: "minutes-correction", chatKey: "1_Communication/Minutes/b.md",
    } })).toBe(false)
    expect(isViewed(correction, { projectPath: "/p", agent: "meeting", target: {
      kind: "minutes-correction", chatKey: "1_Communication/Minutes/a.md",
    } })).toBe(true)
  })

  it("#3616: generated minutes are seen only while their own meeting is on screen", () => {
    const minutes = run({ projectPath: "/p", agent: "meeting", target: { kind: "meeting", meetingId: "m1", minutesRelPath: "minutes.md" } })
    expect(isViewed(minutes, { projectPath: "/p", agent: "meeting" })).toBe(false)
    expect(isViewed(minutes, { projectPath: "/p", agent: "meeting", target: { kind: "meeting", meetingId: "m2" } })).toBe(false)
    expect(isViewed(minutes, { projectPath: "/q", agent: "meeting", target: { kind: "meeting", meetingId: "m1" } })).toBe(false)
    expect(isViewed(minutes, { projectPath: "/p", agent: "meeting", target: { kind: "meeting", meetingId: "m1" } })).toBe(true)
  })

  it("withdraws only the viewed thread and forgets its token once the OS accepted", async () => {
    const path = project()
    const a = await sent({ projectPath: path, target: { kind: "thread", chatId: "a" } })
    const b = await sent({ projectPath: path, target: { kind: "thread", chatId: "b" } })
    state.invoke.mockResolvedValue(accepted())
    await withdrawViewedNotifications({ projectPath: path, agent: "work", target: { kind: "thread", chatId: "b" } })
    expect(withdrawCalls()).toEqual([["notification_withdraw", { tokens: [b] }]])
    expect(activationOf(b)).toBeUndefined()
    expect(activationOf(a)?.target).toEqual({ kind: "thread", chatId: "a" })
    await withdrawViewedNotifications({ projectPath: path, agent: "work", target: { kind: "thread", chatId: "b" } })
    expect(withdrawCalls()).toHaveLength(1)
  })

  it("keeps a refused token clickable and does not ask the OS again", async () => {
    const path = project()
    const token = await sent({ projectPath: path })
    state.invoke.mockResolvedValue(report("granted", { stage: "withdraw", outcome: "refused" }))
    await withdrawViewedNotifications({ projectPath: path, agent: "work", target: { kind: "thread", chatId: "s1" } })
    await withdrawViewedNotifications({ projectPath: path, agent: "work", target: { kind: "thread", chatId: "s1" } })
    expect(withdrawCalls()).toHaveLength(1)
    expect(activationOf(token)?.projectPath).toBe(path)
  })

  it("retries after an IPC failure and records only the fixed word", async () => {
    const path = project()
    const token = await sent({ projectPath: path })
    state.invoke.mockRejectedValueOnce(new Error(`ipc ${path}`))
    await withdrawViewedNotifications({ projectPath: path, agent: "work", target: { kind: "thread", chatId: "s1" } })
    expect(state.log).toHaveBeenLastCalledWith({ event: "completion_notification", notification_outcome: "ipc_failed", agent: "work" })
    state.invoke.mockResolvedValue(accepted())
    await withdrawViewedNotifications({ projectPath: path, agent: "work", target: { kind: "thread", chatId: "s1" } })
    expect(withdrawCalls()).toHaveLength(2)
    expect(activationOf(token)).toBeUndefined()
  })

  it("does not withdraw a notification whose send has not finished", async () => {
    const path = project()
    let finish!: (value: NotificationReport) => void
    state.invoke.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const sending = sendCompletionNotification(run({ projectPath: path }))
    await withdrawViewedNotifications({ projectPath: path, agent: "work", target: { kind: "thread", chatId: "s1" } })
    expect(withdrawCalls()).toHaveLength(0)
    finish(report("granted", { stage: "send", outcome: "accepted" }))
    await sending
  })

  it("withdraws when the window is focused, comes back to the front, or a send finishes", async () => {
    const path = project()
    const viewed: ViewedWork = { projectPath: path, agent: "work", target: { kind: "thread", chatId: "s1" } }
    let focusHandler: ((event: { payload: boolean }) => void) | undefined
    state.onFocusChanged.mockImplementation((h: typeof focusHandler) => { focusHandler = h; return Promise.resolve(() => {}) })
    await sent({ projectPath: path })
    renderHook(() => useWithdrawViewedNotifications(viewed))
    await waitFor(() => expect(focusHandler).toBeDefined())
    // In the background: nothing is withdrawn even though the thread is on screen.
    expect(withdrawCalls()).toHaveLength(0)
    state.invoke.mockResolvedValue(accepted())
    await act(async () => focusHandler!({ payload: true }))
    expect(withdrawCalls()).toHaveLength(1)
    // While in front, a notification for the thread on screen is withdrawn as soon as it is sent.
    state.invoke.mockResolvedValueOnce(report("granted", { stage: "send", outcome: "accepted" }))
    await act(async () => { await sendCompletionNotification(run({ projectPath: path })) })
    expect(withdrawCalls()).toHaveLength(2)
  })

  it("withdraws when the viewed thread changes while the window is in front", async () => {
    const path = project()
    state.isFocused.mockResolvedValue(true)
    const other = await sent({ projectPath: path, target: { kind: "thread", chatId: "other" } })
    state.invoke.mockResolvedValue(accepted())
    const view = renderHook(({ viewed }) => useWithdrawViewedNotifications(viewed), {
      initialProps: { viewed: { projectPath: path, agent: "work", target: { kind: "thread", chatId: "s1" } } as ViewedWork | null },
    })
    await waitFor(() => expect(state.isFocused).toHaveBeenCalled())
    expect(withdrawCalls()).toHaveLength(0)
    view.rerender({ viewed: { projectPath: path, agent: "work", target: { kind: "thread", chatId: "other" } } })
    await waitFor(() => expect(withdrawCalls()).toEqual([["notification_withdraw", { tokens: [other] }]]))
  })

  it("#3435: withdraws a patrol notification only once its dog's home is on screen", async () => {
    const path = project()
    state.isFocused.mockResolvedValue(true)
    const patrol = await sent({ projectPath: path, agent: "plan", target: { kind: "home" } })
    state.invoke.mockResolvedValue(accepted())
    const view = renderHook(({ viewed }) => useWithdrawViewedNotifications(viewed), {
      initialProps: { viewed: { projectPath: path, agent: "plan", target: { kind: "thread", chatId: "s1" } } as ViewedWork | null },
    })
    await waitFor(() => expect(state.isFocused).toHaveBeenCalled())
    expect(withdrawCalls()).toHaveLength(0)
    view.rerender({ viewed: { projectPath: path, agent: "plan", target: { kind: "home" } } })
    await waitFor(() => expect(withdrawCalls()).toEqual([["notification_withdraw", { tokens: [patrol] }]]))
  })
})
