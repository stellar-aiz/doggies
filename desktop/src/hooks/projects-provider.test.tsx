// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest"
import { act, renderHook, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import type { EventCallback } from "@tauri-apps/api/event"
import { ProjectsProvider } from "./projects-provider"
import { useProjects } from "@/hooks/useProjects"
import * as projects from "@/lib/projects"

const sync = vi.hoisted(() => ({
  appLog: vi.fn(),
  emitTo: vi.fn(),
  listen: vi.fn(),
}))

vi.mock("@tauri-apps/api/event", () => ({ emitTo: sync.emitTo, listen: sync.listen }))
vi.mock("@/lib/app-log", () => ({ appendAppLog: sync.appLog }))

vi.mock("@/lib/projects", () => ({
  listProjects: vi.fn(),
  importProject: vi.fn(),
  removeProject: vi.fn(),
  createProject: vi.fn(),
  setFavorite: vi.fn(),
  relinkProject: vi.fn(),
  planRestructure: vi.fn(),
  applyRestructure: vi.fn(),
}))

const wrapper = ({ children }: { children: ReactNode }) => <ProjectsProvider>{children}</ProjectsProvider>

const entry = (name: string) => ({ name, path: `/reg/${name}` })

// 旧 org_root 一括移行シム（localStorage 依存）は #1317 で撤去したため、この provider は
// localStorage を一切触らない。localStorage を使う beforeEach は不要（Node26 の
// localStorage 未提供による全件失敗も同時に解消する）。
describe("ProjectsProvider（#1215 レジストリ正典）", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("起動時にレジストリを読んで projects に反映する（AC-4: 再起動で一覧復元）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([entry("client_a")])

    const { result } = renderHook(() => useProjects(), { wrapper })

    await waitFor(() => expect(result.current.isLoading).toBe(false))
    expect(result.current.projects).toEqual([entry("client_a")])
    expect(projects.listProjects).toHaveBeenCalledTimes(1)
  })

  it("レジストリが空なら projects は空（AC-1: WelcomePage ゲートが働く）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])

    const { result } = renderHook(() => useProjects(), { wrapper })

    await waitFor(() => expect(result.current.isLoading).toBe(false))
    expect(result.current.projects).toEqual([])
  })

  it("removeProject は保存後の全件で projects を更新する（AC-5: 設定から削除）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([entry("a"), entry("b")])
    vi.mocked(projects.removeProject).mockResolvedValue([entry("b")])

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    await result.current.removeProject("/reg/a")
    await waitFor(() => expect(result.current.projects).toEqual([entry("b")]))
    expect(projects.removeProject).toHaveBeenCalledWith(expect.any(String), "/reg/a")
  })

  it("createProject 成功で一覧を更新する（AC-3）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.createProject).mockResolvedValue([entry("NewProj")])

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    await waitFor(async () => {
      await result.current.createProject("/ws/NewProj")
    })
    expect(projects.createProject).toHaveBeenCalledWith(expect.any(String), "/ws/NewProj", undefined, undefined)
    await waitFor(() => expect(result.current.projects).toEqual([entry("NewProj")]))
  })

  it("createProject 失敗は throw し、共有 error を汚さない（#1967）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.createProject).mockRejectedValue(new Error("同名のフォルダが既に存在します"))

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    await expect(result.current.createProject("/ws/Dup")).rejects.toThrow("同名のフォルダが既に存在します")
    expect(result.current.error).toBeNull()
  })

  it("createProject に orgId を渡すと createProject lib へ橋渡しする（#1229）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.createProject).mockResolvedValue([entry("NewProj")])

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    await waitFor(async () => {
      await result.current.createProject("/ws/NewProj", "acme")
    })
    expect(projects.createProject).toHaveBeenCalledWith(expect.any(String), "/ws/NewProj", "acme", undefined)
  })

  it("importProject は既に選ばれた path/orgId をそのまま importProject lib へ渡す（#1229。フォルダ選択はダイアログ側の責務）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.importProject).mockResolvedValue([entry("client_a")])

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    await waitFor(async () => {
      await result.current.importProject("/reg/client_a", "acme")
    })
    expect(projects.importProject).toHaveBeenCalledWith(expect.any(String), "/reg/client_a", "acme", undefined)
    await waitFor(() => expect(result.current.projects).toEqual([entry("client_a")]))
  })

  it("importProject 失敗は throw し、共有 error を汚さない（#1967）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.importProject).mockRejectedValue(new Error("パスが存在しません"))

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    await expect(result.current.importProject("/nope")).rejects.toThrow("パスが存在しません")
    expect(result.current.error).toBeNull()
  })

  // --- インポートの整理（#1932）---------------------------------------------
  //
  // 整理相は共有の isLoading / error に**載せない**（#1967 で書き込み系すべてが同じ形に
  // なったが、失敗時に一覧を読み直す点だけが整理相に固有なので独立して固定する）。

  const PLAN = { items: [], unclassified: [], plan_path: "/reg/client_a/.doggies/restructure/plan.json" }

  it("planRestructure は plan を返し、一覧を更新する", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.planRestructure).mockResolvedValue({ projects: [entry("client_a")], plan: PLAN })

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    let plan: unknown
    await waitFor(async () => {
      plan = await result.current.planRestructure("/reg/client_a", undefined, "strategy")
    })
    expect(plan).toEqual(PLAN)
    expect(projects.planRestructure).toHaveBeenCalledWith(expect.any(String), "/reg/client_a", undefined, "strategy")
    await waitFor(() => expect(result.current.projects).toEqual([entry("client_a")]))
  })

  it("プラン相の実行中も isLoading を立てない（App レベルのゲートを塞がない）", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    let settle: (v: Awaited<ReturnType<typeof projects.planRestructure>>) => void = () => {}
    vi.mocked(projects.planRestructure).mockReturnValue(new Promise((resolve) => (settle = resolve)))

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    const pending = result.current.planRestructure("/reg/client_a")
    expect(result.current.isLoading).toBe(false)

    settle({ projects: [entry("client_a")], plan: PLAN })
    await pending
    expect(result.current.isLoading).toBe(false)
  })

  it("整理相の失敗は throw し、共有 error を汚さずに一覧を読み直す", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.planRestructure).mockRejectedValue(new Error("整理プランを生成できませんでした"))

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    // 登録は整理相の前に済んでいるので、読み直しでは登録済みの 1 件が返る。
    vi.mocked(projects.listProjects).mockResolvedValue([entry("client_a")])

    await expect(result.current.planRestructure("/reg/client_a")).rejects.toThrow(
      "整理プランを生成できませんでした"
    )
    await waitFor(() => expect(result.current.projects).toEqual([entry("client_a")]))
    expect(result.current.error).toBeNull()
  })

  it("applyRestructure は report を返し、一覧を更新する", async () => {
    const report = { moved: [], skipped: [], unclassified: [] }
    vi.mocked(projects.listProjects).mockResolvedValue([])
    vi.mocked(projects.applyRestructure).mockResolvedValue({ projects: [entry("client_a")], report })

    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.isLoading).toBe(false))

    let got: unknown
    await waitFor(async () => {
      got = await result.current.applyRestructure("/reg/client_a", ["a.md"])
    })
    expect(got).toEqual(report)
    expect(projects.applyRestructure).toHaveBeenCalledWith(expect.any(String), "/reg/client_a", ["a.md"])
  })

  // --- 書き込み系は App レベルのゲートを塞がない（#1967 / #1941 / #1922）------------
  //
  // 共有 isLoading / error は「起動時にレジストリを読めているか」を表し、App レベルの
  // 全画面ゲート（#1865）に直結している。ここへ書き込み系を流すと、操作のたびに AppShell
  // ごと unmount され、実行中のハスキーのターン・停止ハンドル・Agent 一覧への publish が
  // 失われる（#1967）。書き込み系は 5 本とも「共有 state を触らない・失敗は throw」で揃える。

  /** never settle の Promise を返し、あとから解決/棄却できるハンドルを渡す。 */
  function deferred<T>() {
    let resolve!: (v: T) => void
    let reject!: (e: unknown) => void
    const promise = new Promise<T>((res, rej) => {
      resolve = res
      reject = rej
    })
    return { promise, resolve, reject }
  }

  const MUTATIONS = [
    {
      name: "createProject",
      lib: () => vi.mocked(projects.createProject),
      call: (p: ReturnType<typeof useProjects>) => p.createProject("/ws/NewProj"),
    },
    {
      name: "importProject",
      lib: () => vi.mocked(projects.importProject),
      call: (p: ReturnType<typeof useProjects>) => p.importProject("/reg/client_a"),
    },
    {
      name: "removeProject",
      lib: () => vi.mocked(projects.removeProject),
      call: (p: ReturnType<typeof useProjects>) => p.removeProject("/reg/a"),
    },
    {
      name: "setFavorite",
      lib: () => vi.mocked(projects.setFavorite),
      call: (p: ReturnType<typeof useProjects>) => p.setFavorite("/reg/a", true),
    },
    {
      name: "relinkProject",
      lib: () => vi.mocked(projects.relinkProject),
      call: (p: ReturnType<typeof useProjects>) => p.relinkProject("/reg/a", "/reg/b"),
    },
  ] as const

  describe.each(MUTATIONS)("書き込み系 $name（#1967）", ({ lib, call }) => {
    it("実行中も共有 isLoading を立てない", async () => {
      vi.mocked(projects.listProjects).mockResolvedValue([entry("a")])
      const pending = deferred<ReturnType<typeof entry>[]>()
      lib().mockReturnValue(pending.promise)

      const { result } = renderHook(() => useProjects(), { wrapper })
      await waitFor(() => expect(result.current.isLoading).toBe(false))

      const running = call(result.current)
      expect(result.current.isLoading).toBe(false)

      pending.resolve([entry("b")])
      await running
      expect(result.current.isLoading).toBe(false)
      await waitFor(() => expect(result.current.projects).toEqual([entry("b")]))
    })

    it("失敗は throw し、共有 error / isLoading を汚さない", async () => {
      vi.mocked(projects.listProjects).mockResolvedValue([entry("a")])
      lib().mockRejectedValue(new Error("レジストリを書き換えられませんでした"))

      const { result } = renderHook(() => useProjects(), { wrapper })
      await waitFor(() => expect(result.current.isLoading).toBe(false))

      await expect(call(result.current)).rejects.toThrow("レジストリを書き換えられませんでした")
      expect(result.current.error).toBeNull()
      expect(result.current.isLoading).toBe(false)
      // 失敗しても一覧は変わらない（書き込みが起きていない）。
      expect(result.current.projects).toEqual([entry("a")])
    })

    it("実行中も initialLoaded を落とさない（AppShell を unmount させない）", async () => {
      vi.mocked(projects.listProjects).mockResolvedValue([entry("a")])
      const pending = deferred<ReturnType<typeof entry>[]>()
      lib().mockReturnValue(pending.promise)

      const { result } = renderHook(() => useProjects(), { wrapper })
      await waitFor(() => expect(result.current.initialLoaded).toBe(true))

      const running = call(result.current)
      expect(result.current.initialLoaded).toBe(true)

      pending.reject(new Error("失敗"))
      await expect(running).rejects.toThrow()
      expect(result.current.initialLoaded).toBe(true)
    })
  })

  // --- 起動ゲートの土台（#1967）---------------------------------------------

  describe("initialLoaded", () => {
    it("初回 load が終わるまで false、成功したら true になる", async () => {
      const pending = deferred<ReturnType<typeof entry>[]>()
      vi.mocked(projects.listProjects).mockReturnValue(pending.promise)

      const { result } = renderHook(() => useProjects(), { wrapper })
      expect(result.current.initialLoaded).toBe(false)
      expect(result.current.isLoading).toBe(true)

      pending.resolve([entry("a")])
      await waitFor(() => expect(result.current.initialLoaded).toBe(true))
    })

    it("初回 load が失敗したら false のまま error を載せる（#1865 の全画面エラー）", async () => {
      vi.mocked(projects.listProjects).mockRejectedValue(new Error("レジストリを読めません"))

      const { result } = renderHook(() => useProjects(), { wrapper })

      await waitFor(() => expect(result.current.isLoading).toBe(false))
      expect(result.current.initialLoaded).toBe(false)
      expect(result.current.error).toContain("レジストリを読めません")
    })

    it("初回 load 失敗後の refresh が成功したら true になり、以後 false へ戻らない", async () => {
      vi.mocked(projects.listProjects).mockRejectedValue(new Error("レジストリを読めません"))

      const { result } = renderHook(() => useProjects(), { wrapper })
      await waitFor(() => expect(result.current.isLoading).toBe(false))

      vi.mocked(projects.listProjects).mockResolvedValue([entry("a")])
      await result.current.refresh()
      await waitFor(() => expect(result.current.initialLoaded).toBe(true))
      expect(result.current.error).toBeNull()

      // 読み直しが失敗しても initialLoaded は落ちない（AppShell を unmount させない）。
      vi.mocked(projects.listProjects).mockRejectedValue(new Error("二度目は読めません"))
      await result.current.refresh()
      await waitFor(() => expect(result.current.error).toContain("二度目は読めません"))
      expect(result.current.initialLoaded).toBe(true)
    })
  })
})

describe("cross-window registry ownership（#1920 / #1967）", () => {
  let receive: EventCallback<unknown>
  const stop = vi.fn()
  const pending = vi.fn()
  const registered = [{ ...entry("a"), org_id: "acme", favorite: true }]
  const plan = { items: [], unclassified: [], plan_path: "/reg/a/plan.json" }
  const settings = ({ children }: { children: ReactNode }) => (
    <ProjectsProvider syncRole="settings" onPendingChange={pending}>{children}</ProjectsProvider>
  )
  const main = ({ children }: { children: ReactNode }) => (
    <ProjectsProvider syncRole="main">{children}</ProjectsProvider>
  )

  function deferred<T>() {
    let resolve!: (value: T) => void
    let reject!: (error: unknown) => void
    const promise = new Promise<T>((res, rej) => {
      resolve = res
      reject = rej
    })
    return { promise, resolve, reject }
  }

  const change = () => act(() => receive({ event: "projects-changed", id: 1, payload: null }))

  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(projects.listProjects).mockResolvedValue([])
    sync.appLog.mockResolvedValue(undefined)
    sync.emitTo.mockResolvedValue(undefined)
    sync.listen.mockImplementation(async (_event, handler) => {
      receive = handler
      return stop
    })
  })

  it("standaloneはcross-window listener/emitterを持たない", async () => {
    vi.mocked(projects.createProject).mockResolvedValue([entry("a")])
    const { result } = renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))

    await act(() => result.current.createProject("/reg/a"))

    expect(sync.listen).not.toHaveBeenCalled()
    expect(sync.emitTo).not.toHaveBeenCalled()
    expect(pending).not.toHaveBeenCalled()
  })

  it("mainのsilent readsはgateを動かさず、逆順完了の古い結果を捨てる", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue(registered)
    const { result } = renderHook(() => useProjects(), { wrapper: main })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))

    const older = deferred<projects.ProjectEntry[]>()
    const newer = deferred<projects.ProjectEntry[]>()
    vi.mocked(projects.listProjects).mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise)
    change()
    change()
    expect(result.current.isLoading).toBe(false)

    await act(async () => newer.resolve([...registered, entry("b")]))
    await act(async () => older.resolve([]))

    expect(result.current.projects).toEqual([...registered, entry("b")])
    expect(result.current.error).toBeNull()
    expect(sync.emitTo).not.toHaveBeenCalled()
  })

  it("mainのsilent read失敗は現在state/gateを維持してapp logへ残す", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue(registered)
    const { result } = renderHook(() => useProjects(), { wrapper: main })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))
    vi.mocked(projects.listProjects).mockRejectedValue(new Error("silent failed"))

    change()

    await waitFor(() => expect(sync.appLog).toHaveBeenCalledWith(expect.stringContaining("silent failed")))
    expect(result.current.projects).toEqual(registered)
    expect(result.current.error).toBeNull()
    expect(result.current.isLoading).toBe(false)
  })

  it("起動readの遅いcompletionは新しいmain silent resultを上書きしない", async () => {
    const initial = deferred<projects.ProjectEntry[]>()
    vi.mocked(projects.listProjects).mockReturnValueOnce(initial.promise).mockResolvedValue(registered)
    const { result } = renderHook(() => useProjects(), { wrapper: main })
    await waitFor(() => expect(sync.listen).toHaveBeenCalledTimes(1))

    change()
    await waitFor(() => expect(result.current.projects).toEqual(registered))
    await act(async () => initial.resolve([]))

    expect(result.current.projects).toEqual(registered)
    expect(result.current.initialLoaded).toBe(true)
    expect(result.current.isLoading).toBe(false)
  })

  it("遅延したmain listener登録をunmount後に解除しcallbackを無視する", async () => {
    const registration = deferred<() => void>()
    sync.listen.mockImplementation((_event, handler) => {
      receive = handler
      return registration.promise
    })
    const view = renderHook(() => useProjects(), { wrapper: main })
    await waitFor(() => expect(view.result.current.initialLoaded).toBe(true))
    view.unmount()

    await act(async () => registration.resolve(stop))
    change()

    expect(stop).toHaveBeenCalledTimes(1)
    expect(projects.listProjects).toHaveBeenCalledTimes(1)
  })

  it("登録をreflectし通知settle後にplan phaseを始め、同一registryを再通知しない", async () => {
    const notification = deferred<void>()
    const second = deferred<Awaited<ReturnType<typeof projects.planRestructure>>>()
    vi.mocked(projects.importProject).mockResolvedValue(registered)
    vi.mocked(projects.planRestructure).mockReturnValue(second.promise)
    sync.emitTo.mockReturnValue(notification.promise)
    const { result } = renderHook(() => useProjects(), { wrapper: settings })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))

    let operation!: ReturnType<typeof result.current.planRestructure>
    act(() => {
      operation = result.current.planRestructure("/reg/a", "acme", "strategy")
    })

    await waitFor(() => expect(sync.emitTo).toHaveBeenCalledTimes(1))
    expect(result.current.projects).toEqual(registered)
    expect(projects.planRestructure).not.toHaveBeenCalled()
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true])

    await act(async () => notification.resolve())
    expect(projects.planRestructure).toHaveBeenCalledExactlyOnceWith(
      expect.any(String), "/reg/a", "acme", "strategy"
    )
    await act(async () => second.resolve({ projects: [...registered], plan }))
    await expect(operation).resolves.toEqual(plan)

    expect(sync.emitTo).toHaveBeenCalledExactlyOnceWith("main", "projects-changed")
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
    expect(result.current.isLoading).toBe(false)
    expect(result.current.error).toBeNull()
  })

  it("registration phase失敗はactual registryをrecover/emitして元errorをthrowする", async () => {
    const failure = new Error("registration failed")
    vi.mocked(projects.importProject).mockRejectedValue(failure)
    const { result } = renderHook(() => useProjects(), { wrapper: settings })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))
    vi.mocked(projects.listProjects).mockResolvedValue(registered)

    await act(async () => {
      await expect(result.current.planRestructure("/reg/a")).rejects.toBe(failure)
    })

    expect(result.current.projects).toEqual(registered)
    expect(projects.planRestructure).not.toHaveBeenCalled()
    expect(sync.emitTo).toHaveBeenCalledTimes(1)
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
    expect(result.current.error).toBeNull()
    expect(result.current.isLoading).toBe(false)
  })

  it("phase1通知待ち中のmutationより後に始まるplan phaseが最新stateを所有する", async () => {
    const notification = deferred<void>()
    vi.mocked(projects.importProject).mockResolvedValue(registered)
    vi.mocked(projects.createProject).mockResolvedValue([...registered, entry("between")])
    vi.mocked(projects.planRestructure).mockResolvedValue({
      projects: [...registered, entry("between"), entry("planned")],
      plan,
    })
    sync.emitTo.mockReturnValueOnce(notification.promise).mockResolvedValue(undefined)
    const { result } = renderHook(() => useProjects(), { wrapper: settings })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))

    const planning = result.current.planRestructure("/reg/a")
    await waitFor(() => expect(sync.emitTo).toHaveBeenCalledTimes(1))
    await act(() => result.current.createProject("/reg/between"))
    expect(result.current.projects).toEqual([...registered, entry("between")])

    await act(async () => notification.resolve())
    await planning

    expect(result.current.projects).toEqual([...registered, entry("between"), entry("planned")])
    expect(sync.emitTo).toHaveBeenCalledTimes(3)
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
  })

  it("plan phase失敗は新しいactual registryだけをemitして元errorをthrowする", async () => {
    const failure = new Error("plan failed")
    vi.mocked(projects.importProject).mockResolvedValue(registered)
    vi.mocked(projects.planRestructure).mockRejectedValue(failure)
    const { result } = renderHook(() => useProjects(), { wrapper: settings })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))
    vi.mocked(projects.listProjects).mockResolvedValue([...registered, entry("b")])

    await act(async () => {
      await expect(result.current.planRestructure("/reg/a")).rejects.toBe(failure)
    })

    expect(result.current.projects).toEqual([...registered, entry("b")])
    expect(sync.emitTo).toHaveBeenCalledTimes(2)
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
    expect(result.current.error).toBeNull()
  })

  it("settings mutationのsemantic no-opはstate通知を増やさない", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue(registered)
    vi.mocked(projects.createProject).mockResolvedValue([...registered])
    const { result } = renderHook(() => useProjects(), { wrapper: settings })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))

    await act(() => result.current.createProject("/reg/a"))

    expect(sync.emitTo).not.toHaveBeenCalled()
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
  })

  it("overlapping mutationsはpendingを集約し、古いcompletionでstateを戻さない", async () => {
    vi.mocked(projects.listProjects).mockResolvedValue(registered)
    const older = deferred<projects.ProjectEntry[]>()
    const newer = deferred<projects.ProjectEntry[]>()
    vi.mocked(projects.createProject).mockReturnValue(older.promise)
    vi.mocked(projects.removeProject).mockReturnValue(newer.promise)
    const { result } = renderHook(() => useProjects(), { wrapper: settings })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))

    const first = result.current.createProject("/reg/old")
    const second = result.current.removeProject("/reg/a")
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true])

    await act(async () => newer.resolve([entry("new")]))
    await second
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true])
    await act(async () => older.resolve([entry("old")]))
    await first

    expect(result.current.projects).toEqual([entry("new")])
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
  })

  it("mutation/notification失敗でもpendingをfinallyで解除しshared gateを汚さない", async () => {
    vi.mocked(projects.createProject).mockResolvedValue(registered)
    sync.emitTo.mockRejectedValue(new Error("notify failed"))
    const { result } = renderHook(() => useProjects(), { wrapper: settings })
    await waitFor(() => expect(result.current.initialLoaded).toBe(true))

    await act(() => result.current.createProject("/reg/a"))

    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false])
    expect(result.current.projects).toEqual(registered)
    expect(result.current.error).toBeNull()
    expect(result.current.isLoading).toBe(false)
    expect(sync.appLog).toHaveBeenCalledWith(expect.stringContaining("notify failed"))

    vi.mocked(projects.removeProject).mockRejectedValue(new Error("mutation failed"))
    await act(async () => {
      await expect(result.current.removeProject("/reg/a")).rejects.toThrow("mutation failed")
    })
    expect(pending.mock.calls.map(([value]) => value)).toEqual([true, false, true, false])
    expect(result.current.error).toBeNull()
  })
})
