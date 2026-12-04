import { useEffect, useState } from "react"
import { emit, listen, type UnlistenFn } from "@tauri-apps/api/event"
import { getCurrentWindow } from "@tauri-apps/api/window"
import { isTauri } from "@tauri-apps/api/core"
import { settingsWindowTitle } from "@/lib/build-channel"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { applyLanguage, i18n, isUiLanguage, LANGUAGE_EVENT, LANGUAGE_STORAGE_KEY, logLanguage, restoredLanguage, translate, type UiLanguage } from "@/lib/i18n"

/** Mount once in each renderer root. No AI/session provider is remounted on change. */
export function useLanguageSync() {
  const [error, setError] = useState<string | null>(null)
  const { t } = useUiTranslation()
  useEffect(() => {
    let disposed = false
    let unlisten: UnlistenFn | undefined
    const updateTitle = () => {
      if (isTauri() && new URLSearchParams(location.search).get("window") === "settings") {
        void getCurrentWindow().setTitle(settingsWindowTitle(translate("設定"))).catch((failure) => {
          if (!disposed) setError("設定ウィンドウのタイトルを変更できませんでした")
          logLanguage("title", "failed", undefined, failure)
        })
      }
    }
    const restore = () => {
      const restored = restoredLanguage()
      applyLanguage(restored.language)
      if (restored.error) setError(restored.error)
    }
    i18n.on("languageChanged", updateTitle)
    restore()
    updateTitle()
    if (isTauri()) {
      void listen<unknown>(LANGUAGE_EVENT, ({ payload }) => {
        if (disposed) return
        if (!isUiLanguage(payload)) { logLanguage("receive", "rejected"); return }
        logLanguage("receive", "succeeded", payload)
        applyLanguage(payload)
      }).then((stop) => {
        if (disposed) { stop(); return }
        unlisten = stop
        logLanguage("subscribe", "succeeded")
        restore() // Covers a change while listener registration was pending.
      }).catch((failure) => {
        if (!disposed) setError("言語の同期を開始できませんでした")
        logLanguage("subscribe", "failed", undefined, failure)
      })
    }
    return () => {
      disposed = true
      unlisten?.()
      i18n.off("languageChanged", updateTitle)
      logLanguage("unsubscribe", "succeeded")
    }
  }, [])
  return error ? t(error) : null
}

export function useLanguage() {
  const { t } = useUiTranslation()
  const [error, setError] = useState<string | null>(null)
  const language: UiLanguage = i18n.language === "en" ? "en" : "ja"
  const setLanguage = async (next: UiLanguage) => {
    if (!isUiLanguage(next)) { logLanguage("save", "rejected"); return }
    setError(null)
    try {
      localStorage.setItem(LANGUAGE_STORAGE_KEY, next)
    } catch (failure) {
      setError("言語を保存できませんでした")
      logLanguage("save", "failed", next, failure)
      return
    }
    logLanguage("save", "succeeded", next)
    applyLanguage(next)
    if (!isTauri()) return
    try {
      await emit(LANGUAGE_EVENT, next)
      logLanguage("send", "succeeded", next)
    } catch (failure) {
      setError("言語は保存されましたが、別ウィンドウへの同期に失敗しました")
      logLanguage("send", "failed", next, failure)
    }
  }
  return { language, setLanguage, error: error ? t(error) : null }
}
