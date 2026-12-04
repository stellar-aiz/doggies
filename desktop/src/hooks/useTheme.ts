import { useCallback, useEffect, useState } from "react"
import { emit, listen, type UnlistenFn } from "@tauri-apps/api/event"
import { appendAppLog } from "@/lib/app-log"

type Theme = "light" | "dark"

const isTheme = (value: unknown): value is Theme => value === "light" || value === "dark"

function recordFailure(context: string, error: unknown) {
  const detail = error instanceof Error ? error.message : String(error)
  const message = `[theme] ${context}: ${detail}`
  console.error(message)
  try {
    void appendAppLog(message).catch((logError) => {
      console.error("[theme] failed to append app log", logError)
    })
  } catch (logError) {
    console.error("[theme] failed to append app log", logError)
  }
}

function restoredTheme(): { theme: Theme; error: string | null } {
  try {
    const value = localStorage.getItem("theme")
    if (isTheme(value)) return { theme: value, error: null }
    return { theme: "light", error: null }
  } catch (error) {
    recordFailure("restore failed", error)
    return { theme: "light", error: "テーマを読み込めませんでした" }
  }
}

const applyTheme = (theme: Theme) => document.documentElement.classList.toggle("dark", theme === "dark")

export function useTheme() {
  const [initial] = useState(restoredTheme)
  const [theme, setThemeState] = useState<Theme>(initial.theme)
  const [error, setError] = useState<string | null>(initial.error)

  useEffect(() => {
    let disposed = false
    let unlisten: UnlistenFn | undefined
    applyTheme(initial.theme)
    void (async () => {
      try {
        const stop = await listen<unknown>("theme-changed", ({ payload }) => {
          if (disposed || !isTheme(payload)) return
          applyTheme(payload)
          setThemeState(payload)
        })
        if (disposed) {
          stop()
          return
        }
        unlisten = stop
        // Cover a save that happened between initial render and listener registration.
        const restored = restoredTheme()
        applyTheme(restored.theme)
        setThemeState(restored.theme)
        if (restored.error) setError(restored.error)
      } catch (listenError) {
        if (!disposed) {
          setError("テーマの同期を開始できませんでした")
          recordFailure("listener registration failed", listenError)
        }
      }
    })()
    return () => {
      disposed = true
      unlisten?.()
    }
  }, [initial])

  const setTheme = useCallback(async (next: Theme) => {
    if (!isTheme(next)) return
    setError(null)
    try {
      localStorage.setItem("theme", next)
    } catch (storageError) {
      setError("テーマを保存できませんでした")
      recordFailure("save failed", storageError)
      return
    }
    applyTheme(next)
    setThemeState(next)
    try {
      await emit("theme-changed", next)
    } catch (emitError) {
      setError("テーマは保存されましたが、別ウィンドウへの同期に失敗しました")
      recordFailure("broadcast failed", emitError)
    }
  }, [])

  const toggleTheme = () => {
    void setTheme(theme === "light" ? "dark" : "light")
  }

  return { theme, setTheme, toggleTheme, error }
}
