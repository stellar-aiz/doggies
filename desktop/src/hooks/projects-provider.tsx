import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { emitTo, listen, type UnlistenFn } from "@tauri-apps/api/event"
import {
  applyRestructure as applyRestructureLib,
  importProject as importProjectLib,
  createProject as createProjectLib,
  listProjects,
  planRestructure as planRestructureLib,
  relinkProject as relinkProjectLib,
  removeProject as removeProjectLib,
  setFavorite as setFavoriteLib,
  type ProjectEntry,
  type ProjectType,
} from "@/lib/projects"
import { appendAppLog } from "@/lib/app-log"
import { REPO_ROOT } from "@/lib/repoRoot"
import { ProjectsContext, type ProjectsContextType } from "@/hooks/useProjects"

type SyncRole = "standalone" | "main" | "settings"

type Props = {
  children: ReactNode
  syncRole?: SyncRole
  onPendingChange?: (pending: boolean) => void
}

// Registry identity is its ordered persisted fields, not object insertion order.
const sameProjects = (left: ProjectEntry[], right: ProjectEntry[]) =>
  left.length === right.length && left.every((project, index) => {
    const other = right[index]
    return project.name === other.name && project.path === other.path && project.org_id === other.org_id &&
      project.org_name === other.org_name &&
      !!project.favorite === !!other.favorite && !!project.missing === !!other.missing
  })

const errorDetail = (error: unknown) => error instanceof Error ? error.message : String(error)

function recordSyncFailure(context: string, error: unknown) {
  const message = `[projects-sync] ${context}: ${errorDetail(error)}`
  console.error(message)
  try {
    void appendAppLog(message).catch((logError) => {
      console.error("[projects-sync] failed to append app log", logError)
    })
  } catch (logError) {
    console.error("[projects-sync] failed to append app log", logError)
  }
}

export function ProjectsProvider({ children, syncRole = "standalone", onPendingChange }: Props) {
  const [projects, setProjects] = useState<ProjectEntry[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [initialLoaded, setInitialLoaded] = useState(false)
  const currentProjects = useRef<ProjectEntry[]>([])
  const generation = useRef(0)
  const started = useRef(false)
  const mounted = useRef(false)
  const pendingCount = useRef(0)
  const pendingCallback = useRef(onPendingChange)

  useEffect(() => {
    pendingCallback.current = onPendingChange
  }, [onPendingChange])

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const notifyPending = useCallback((pending: boolean) => {
    if (!mounted.current) return
    try {
      pendingCallback.current?.(pending)
    } catch (callbackError) {
      recordSyncFailure(`pending callback failed (pending=${pending})`, callbackError)
    }
  }, [])

  // Mutations use a count so overlapping work owns one true→false pending span.
  const beginPending = useCallback(() => {
    const wasIdle = pendingCount.current === 0
    pendingCount.current += 1
    if (syncRole === "settings" && wasIdle) notifyPending(true)
    let finished = false
    return () => {
      if (finished) return
      finished = true
      pendingCount.current = Math.max(0, pendingCount.current - 1)
      if (syncRole === "settings" && pendingCount.current === 0) notifyPending(false)
    }
  }, [notifyPending, syncRole])

  // Only the newest local request may replace the reflected registry. Settings emits
  // after local reflection and waits for the notification attempt to settle (#1920).
  const reflect = useCallback(async (next: ProjectEntry[], request: number, notify: boolean) => {
    if (!mounted.current || request !== generation.current) return false
    const changed = !sameProjects(currentProjects.current, next)
    if (!changed) return false
    currentProjects.current = next
    setProjects(next)
    if (syncRole === "settings" && notify) {
      try {
        await emitTo("main", "projects-changed")
      } catch (emitError) {
        recordSyncFailure("main notification failed after registry reflection", emitError)
      }
    }
    return true
  }, [syncRole])

  // Shared isLoading/error belong only to startup and explicit refresh (#1967).
  const readRegistry = useCallback(async () => {
    const request = ++generation.current
    try {
      const next = await listProjects(REPO_ROOT)
      await reflect(next, request, false)
      if (mounted.current && request === generation.current) setInitialLoaded(true)
    } catch (readError) {
      if (mounted.current && request === generation.current) setError(errorDetail(readError))
    } finally {
      if (mounted.current) setIsLoading(false)
    }
  }, [reflect])

  // StrictMode must not spawn the registry subprocess twice.
  useEffect(() => {
    if (started.current) return
    started.current = true
    void readRegistry()
  }, [readRegistry])

  // Main receives settings-originated changes through a silent read. This never
  // touches shared loading/error and therefore cannot unmount AppShell (#1967).
  useEffect(() => {
    if (syncRole !== "main") return
    let disposed = false
    let unlisten: UnlistenFn | undefined

    const silentRefresh = async () => {
      const request = ++generation.current
      try {
        const next = await listProjects(REPO_ROOT)
        if (disposed) return
        await reflect(next, request, false)
        if (mounted.current && request === generation.current) setInitialLoaded(true)
      } catch (syncError) {
        if (!disposed && mounted.current && request === generation.current) {
          recordSyncFailure("main silent registry read failed", syncError)
        }
      }
    }

    void (async () => {
      try {
        const stop = await listen("projects-changed", () => {
          if (!disposed) void silentRefresh()
        })
        if (disposed) stop()
        else unlisten = stop
      } catch (listenError) {
        if (!disposed) recordSyncFailure("main listener registration failed", listenError)
      }
    })()

    return () => {
      disposed = true
      unlisten?.()
    }
  }, [reflect, syncRole])

  // Recovery uses the originating operation generation. If newer work has begun,
  // its completion owns reflection instead of this older recovery snapshot.
  const recover = useCallback(async (request: number, context: string, originalError: unknown) => {
    try {
      const next = await listProjects(REPO_ROOT)
      await reflect(next, request, true)
    } catch (recoveryError) {
      recordSyncFailure(
        `${context} recovery failed (original=${errorDetail(originalError)})`,
        recoveryError
      )
    }
  }, [reflect])

  const mutate = useCallback(async (action: () => Promise<ProjectEntry[]>): Promise<void> => {
    const finishPending = beginPending()
    const request = ++generation.current
    try {
      await reflect(await action(), request, true)
    } finally {
      finishPending()
    }
  }, [beginPending, reflect])

  const syncProjects = useCallback(async <T extends { projects: ProjectEntry[] }>(
    action: () => Promise<T>,
    context: string
  ): Promise<T> => {
    const finishPending = beginPending()
    const request = ++generation.current
    try {
      const result = await action()
      await reflect(result.projects, request, true)
      return result
    } catch (operationError) {
      await recover(request, context, operationError)
      throw operationError
    } finally {
      finishPending()
    }
  }, [beginPending, recover, reflect])

  const refresh = useCallback(async () => {
    setIsLoading(true)
    setError(null)
    await readRegistry()
  }, [readRegistry])

  const importProject = useCallback(
    (path: string, orgId?: string, projectType?: ProjectType) =>
      mutate(() => importProjectLib(REPO_ROOT, path, orgId, projectType)),
    [mutate]
  )

  // Settings preserves old #1920's two-phase ordering: registration is reflected
  // and its notification settles before the long restructure-plan subprocess begins.
  // Standalone callers keep latest-main's existing single-command behavior.
  const planRestructure = useCallback(async (path: string, orgId?: string, projectType?: ProjectType) => {
    if (syncRole !== "settings") {
      return (await syncProjects(
        () => planRestructureLib(REPO_ROOT, path, orgId, projectType),
        "plan restructure"
      )).plan
    }

    const finishPending = beginPending()
    let request = ++generation.current
    try {
      const registered = await importProjectLib(REPO_ROOT, path, orgId, projectType)
      await reflect(registered, request, true)
      // Phase 2 begins only after phase-1 notification settles. Give it a fresh
      // generation so work started during that settlement is ordered correctly.
      request = ++generation.current
      const result = await planRestructureLib(REPO_ROOT, path, orgId, projectType)
      await reflect(result.projects, request, true)
      return result.plan
    } catch (operationError) {
      await recover(request, "plan restructure", operationError)
      throw operationError
    } finally {
      finishPending()
    }
  }, [beginPending, recover, reflect, syncProjects, syncRole])

  const applyRestructure = useCallback(
    async (path: string, sources: string[]) =>
      (await syncProjects(
        () => applyRestructureLib(REPO_ROOT, path, sources),
        "apply restructure"
      )).report,
    [syncProjects]
  )

  const createProject = useCallback(
    (path: string, orgId?: string, projectType?: ProjectType) =>
      mutate(() => createProjectLib(REPO_ROOT, path, orgId, projectType)),
    [mutate]
  )

  const removeProject = useCallback(
    (path: string) => mutate(() => removeProjectLib(REPO_ROOT, path)),
    [mutate]
  )

  const setFavorite = useCallback(
    (path: string, favorite: boolean) => mutate(() => setFavoriteLib(REPO_ROOT, path, favorite)),
    [mutate]
  )

  const relinkProject = useCallback(
    (oldPath: string, newPath: string) => mutate(() => relinkProjectLib(REPO_ROOT, oldPath, newPath)),
    [mutate]
  )

  const value = useMemo<ProjectsContextType>(
    () => ({
      projects,
      isLoading,
      error,
      initialLoaded,
      refresh,
      importProject,
      planRestructure,
      applyRestructure,
      createProject,
      removeProject,
      setFavorite,
      relinkProject,
    }),
    [
      projects,
      isLoading,
      error,
      initialLoaded,
      refresh,
      importProject,
      planRestructure,
      applyRestructure,
      createProject,
      removeProject,
      setFavorite,
      relinkProject,
    ]
  )

  return <ProjectsContext.Provider value={value}>{children}</ProjectsContext.Provider>
}
