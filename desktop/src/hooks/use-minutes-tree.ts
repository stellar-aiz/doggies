import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { getCurrentWindow } from "@tauri-apps/api/window"
import { appendAppLog } from "@/lib/app-log"
import { listMinutesDir, type MinutesEntry } from "@/lib/project-files"
import { MINUTES_ROOT } from "@/lib/project-paths"
import { DirListError } from "@/lib/tree"

// シェパードの左の議事録一覧（#3636）。`Minutes/` 直下から実際の階層を見せ、開いたフォルダの直下だけを
// 右ツリーと同じ `listProjectDir` で読む。全体の列挙（list-tree）はしない。
//
// 一覧は表示した後にも整備・手作業で動く。表示中の階層（直下と開いているフォルダ）を、合図（`triggers` の
// どれかが変わる・`refresh()`・ウィンドウのフォーカス復帰）のたびに世代を上げて読み直す。読み直しの間も
// 表示は消さずに差し替える。応答は要求した時点のプロジェクトと世代を持ち、プロジェクトを替えた後に届いた
// 結果や、新しい世代を表示した後に届いた古い結果は捨てる。

export type MinutesDirState =
  | { status: "ready"; gen: number; folders: string[]; minutes: MinutesEntry[] }
  | { status: "missing"; gen: number }
  | { status: "error"; gen: number; message: string }

type TreeState = {
  projectDir: string | undefined
  /** 前回の描画で見た合図。変わったら世代を上げる。 */
  triggers: string
  gen: number
  /** いまの世代を上げた理由。applog の `reason` に載せる。 */
  reason: string
  dirs: Map<string, MinutesDirState>
  open: string[]
}

const EMPTY: Map<string, MinutesDirState> = new Map()

/** applog（`[shepherd-minutes]`）。語彙は `doggies doctor shepherd` の正本（core/dogs/shepherd/doctor.md）にある。名前・パスは載せない。 */
export function recordMinutesRail(line: string): void {
  try {
    void appendAppLog(`[shepherd-minutes] ${line}`).catch(() => {})
  } catch { /* 記録の失敗で一覧を止めない。 */ }
}

/** `Minutes/` からの深さ（直下は 0）。 */
export const minutesDepth = (relPath: string) =>
  relPath === MINUTES_ROOT ? 0 : relPath.slice(MINUTES_ROOT.length + 1).split("/").length

/**
 * `triggers` は「外から動いたかもしれない」の合図（名前 → 値）。どれかの値が変わると表示中の階層を読み直す。
 * `enabled` が false の間は読まない（会議中など一覧を出していないとき）。
 */
export function useMinutesTree(projectDir: string | undefined, triggers: Record<string, string | number | boolean | null>, enabled: boolean) {
  const triggerKey = JSON.stringify(triggers)
  const [state, setState] = useState<TreeState>(() => ({ projectDir, triggers: triggerKey, gen: 0, reason: "initial", dirs: EMPTY, open: [] }))
  let current = state
  if (state.projectDir !== projectDir) {
    // プロジェクトを替えたら前の一覧・開き方を持ち越さない（描画中の state 調整。effect で同期 setState しない）。
    current = { projectDir, triggers: triggerKey, gen: state.gen + 1, reason: "project", dirs: EMPTY, open: [] }
    setState(current)
  } else if (state.triggers !== triggerKey) {
    const before = JSON.parse(state.triggers) as Record<string, unknown>
    const changed = Object.keys(triggers).filter((name) => before[name] !== triggers[name]).join(",")
    current = { ...state, triggers: triggerKey, gen: state.gen + 1, reason: changed || "triggers" }
    setState(current)
  }
  const { gen, reason, dirs, open } = current

  // 応答の受け入れ判定に使う「いまの世代」。refresh は描画を待たず同期に進める。
  const genRef = useRef(gen)
  useEffect(() => {
    genRef.current = gen
  }, [gen])

  const refresh = useCallback((why: string) => {
    genRef.current += 1
    setState((prev) => ({ ...prev, gen: prev.gen + 1, reason: why }))
  }, [])

  // ウィンドウに戻ったら表示中の階層を読み直す（右ツリーの #1334 と同じ契機）。
  useEffect(() => {
    let unlisten: Promise<() => void> | undefined
    try {
      unlisten = getCurrentWindow().onFocusChanged(({ payload: focused }) => {
        if (focused) refresh("focus")
      })
    } catch {
      return // Tauri の外（テストなど）ではフォーカスを見ない。
    }
    return () => {
      void unlisten?.then((f) => f()).catch(() => {})
    }
  }, [refresh])

  // 表示中（直下と、祖先がすべて開いているフォルダ）の階層。
  const visible = useMemo(() => {
    const openSet = new Set(open)
    const result = [MINUTES_ROOT]
    const walk = (rel: string) => {
      const listed = dirs.get(rel)
      if (listed?.status !== "ready") return
      for (const folder of listed.folders) {
        if (!openSet.has(folder)) continue
        result.push(folder)
        walk(folder)
      }
    }
    walk(MINUTES_ROOT)
    return result
  }, [dirs, open])

  // 同じ階層を同時に 2 本読まない。終わるたびに settled を進め、読んでいる間に上がった世代を取り直させる。
  const inflight = useRef(new Set<string>())
  const [settled, setSettled] = useState(0)
  const currentProject = useRef(projectDir)
  useEffect(() => {
    currentProject.current = projectDir
  }, [projectDir])

  useEffect(() => {
    if (!enabled || !projectDir) return
    for (const rel of visible) {
      const listed = dirs.get(rel)
      if (listed && listed.gen >= gen) continue
      const key = `${projectDir}\0${rel}`
      if (inflight.current.has(key)) continue
      inflight.current.add(key)
      const requested = gen
      const depth = minutesDepth(rel)
      // 初めて開いたフォルダは、世代の理由ではなく「開いた」で残す。
      const why = !listed && depth > 0 ? "expand" : reason
      const apply = (result: MinutesDirState, line: string) => {
        // 要求した世代がいまの世代でなければ（プロジェクト替え・再読込・A→B→A を含む）反映もレディの記録もしない。
        // 取り直しは settled の更新で effect が行う。
        if (currentProject.current !== projectDir || genRef.current !== requested) {
          recordMinutesRail(`listed outcome=stale depth=${depth} reason=${why}`)
          return
        }
        recordMinutesRail(line)
        setState((prev) => {
          if (prev.projectDir !== projectDir || prev.gen !== requested) return prev
          const existing = prev.dirs.get(rel)
          if (existing && existing.gen > requested) return prev
          return { ...prev, dirs: new Map(prev.dirs).set(rel, result) }
        })
      }
      // 同期に投げる失敗（呼べない口など）も、この階層の失敗として表示に出す。
      Promise.resolve()
        .then(() => listMinutesDir(projectDir, rel))
        .then((view) => apply(
          { status: "ready", gen: requested, ...view },
          `listed outcome=ready depth=${depth} folders=${view.folders.length} minutes=${view.minutes.length} reason=${why}`,
        ))
        .catch((error: unknown) => {
          const kind = error instanceof DirListError ? error.kind : "ipc"
          if (kind === "missing") apply({ status: "missing", gen: requested }, `listed outcome=missing depth=${depth} reason=${why}`)
          else apply(
            { status: "error", gen: requested, message: error instanceof Error ? error.message : String(error) },
            `listed outcome=failed kind=${kind} depth=${depth} reason=${why}`,
          )
        })
        .finally(() => {
          inflight.current.delete(key)
          setSettled((n) => n + 1)
        })
    }
  }, [enabled, projectDir, visible, dirs, gen, reason, settled])

  const openSet = useMemo(() => new Set(open), [open])
  const toggle = useCallback((rel: string) => {
    setState((prev) => ({
      ...prev,
      open: prev.open.includes(rel) ? prev.open.filter((p) => p !== rel) : [...prev.open, rel],
    }))
  }, [])

  return { dirs, gen, isOpen: (rel: string) => openSet.has(rel), toggle, refresh }
}
