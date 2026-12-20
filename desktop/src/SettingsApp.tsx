import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { uiMessage, type UiMessage } from "@/lib/ui-message"
import { useLanguageSync } from "@/hooks/useLanguage"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useCallback, useEffect, useRef, useState } from "react"
import { getCurrentWindow } from "@tauri-apps/api/window"
import { ZoomIndicator } from "@/components/zoom-indicator"
import type { UnlistenFn } from "@tauri-apps/api/event"
import { Button } from "@/components/ui/button"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { ProjectsProvider } from "@/hooks/projects-provider"
import { SecretsProvider } from "@/hooks/secrets-provider"
import { appendAppLog } from "@/lib/app-log"
import { DevelopmentBadge } from "@/components/development-badge"
import { WindowFrame } from "@/components/ui/window-frame"
import { ScrollViewport } from "@/components/ui/pane"
import { isDevelopmentBuild } from "@/lib/build-channel"
import SettingsPage from "@/pages/SettingsPage"

function recordFailure(context: string, error: unknown) {
  const detail = error instanceof Error ? error.message : String(error)
  const message = `[settings-window] ${context}: ${detail}`
  console.error(message)
  void appendAppLog(message).catch((logError) => {
    console.error("[settings-window] failed to append app log", logError)
  })
}

/** Only settings providers live here; main's AI/session providers never mount. */
export default function SettingsApp() {
  const languageError = useLanguageSync()
  useUiTranslation()
  const dirty = useRef(false)
  const projectPending = useRef(false)
  const backendPending = useRef(false)
  const destroying = useRef(false)
  const [confirm, setConfirm] = useState(false)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const onDirtyChange = useCallback((value: boolean) => {
    dirty.current = value
  }, [])
  const onProjectPendingChange = useCallback((value: boolean) => {
    projectPending.current = value
  }, [])
  const onBackendPendingChange = useCallback((value: boolean) => {
    backendPending.current = value
  }, [])
  const isPending = useCallback(() => projectPending.current || backendPending.current, [])

  const attemptDestroy = useCallback(async () => {
    if (destroying.current) return
    if (isPending()) {
      setConfirm(false)
      setError(uiMessage("設定を保存中です。完了してから閉じてください。"))
      return
    }
    destroying.current = true
    setConfirm(false)
    setError(null)
    try {
      await getCurrentWindow().destroy()
      // Keep single-flight until actual destruction. Rust owns main recovery.
    } catch (destroyError) {
      destroying.current = false
      setConfirm(false)
      setError(uiMessage("設定ウィンドウを閉じられませんでした。もう一度お試しください。"))
      recordFailure("destroy failed", destroyError)
    }
  }, [isPending])

  const requestClose = useCallback(() => {
    if (destroying.current) return
    if (isPending()) {
      setConfirm(false)
      setError(uiMessage("設定を保存中です。完了してから閉じてください。"))
    } else if (dirty.current) {
      setError(null)
      setConfirm(true)
    } else {
      void attemptDestroy()
    }
  }, [attemptDestroy, isPending])

  useEffect(() => {
    let disposed = false
    let unlisten: UnlistenFn | undefined
    void (async () => {
      try {
        const stop = await getCurrentWindow().onCloseRequested((event) => {
          if (disposed) return
          // Hijack the native close only when there is something to ask. A settings
          // window with nothing pending closes natively, so x still works when this
          // webview's own close path is broken -- and main, which is never disabled
          // (`settings_window.rs`), is never left unreachable behind it (#2021).
          if (!dirty.current && !isPending()) return
          event.preventDefault()
          requestClose()
        })
        if (disposed) stop()
        else unlisten = stop
      } catch (listenError) {
        if (!disposed) {
          setError(uiMessage("終了確認を開始できませんでした。"))
          recordFailure("close listener registration failed", listenError)
        }
      }
    })()
    return () => {
      disposed = true
      unlisten?.()
    }
  }, [isPending, requestClose])

  return (
    <ProjectsProvider syncRole="settings" onPendingChange={onProjectPendingChange}>
      <SecretsProvider>
        <WindowFrame className={`bg-background text-foreground ${isDevelopmentBuild ? "development-chrome" : ""}`} header={<>
          <div className="mx-auto flex max-w-3xl items-center justify-between px-4 pt-4">
            <div className="flex items-center gap-2"><h1 className="text-xl font-semibold">{uiT("設定")}</h1><DevelopmentBadge /></div>
            <div className="flex items-center gap-3"><ZoomIndicator className="text-xs text-muted-foreground" /><Button type="button" onClick={requestClose}>{uiT("閉じる")}</Button></div>
          </div>
          {(error || languageError) && <ScrollViewport className="max-h-24 flex-none break-words">
          {error && (
            <p role="alert" className="mx-auto max-w-3xl px-4 pt-2 text-sm text-destructive">
              {renderUiMessage(error)}
            </p>
          )}
          {languageError && <p role="alert" className="mx-auto max-w-3xl px-4 text-sm text-destructive">{renderUiMessage(languageError)}</p>}
          </ScrollViewport>}
        </>}>
          <ScrollViewport className="settings-content"><SettingsPage onDirtyChange={onDirtyChange} onPendingChange={onBackendPendingChange} /></ScrollViewport>
        </WindowFrame>
        <AlertDialog open={confirm} onOpenChange={setConfirm}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{uiT("保存せずに閉じますか？")}</AlertDialogTitle>
              <AlertDialogDescription>{uiT("未保存のシークレット入力があります。")}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>{uiT("設定に戻る")}</AlertDialogCancel>
              <AlertDialogAction onClick={() => void attemptDestroy()}>{uiT("保存せず閉じる")}</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </SecretsProvider>
    </ProjectsProvider>
  )
}
