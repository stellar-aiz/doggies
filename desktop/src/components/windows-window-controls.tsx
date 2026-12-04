import { useEffect, useState } from "react"
import { type UnlistenFn } from "@tauri-apps/api/event"
import { getCurrentWindow } from "@tauri-apps/api/window"
import { Minus, Square, Copy, X } from "lucide-react"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { appendAppLog, recordAppDiagnostic } from "@/lib/app-log"

function logWindowFailure(action: string, failure: unknown) {
  recordAppDiagnostic({ event: "renderer_error", error_type: "error", file: "app_source" })
  const detail = failure instanceof Error ? failure.message : String(failure)
  void appendAppLog(`[window-controls] ${action}: ${detail}`).catch(() => {})
}

/** Windows main window chrome; close() preserves the native CloseRequested path. */
export function WindowsWindowControls() {
  const { t } = useUiTranslation()
  const [maximized, setMaximized] = useState(false)
  useEffect(() => {
    const window = getCurrentWindow()
    let disposed = false
    let unlisten: UnlistenFn | undefined
    const refresh = () => {
      void window.isMaximized().then(value => {
        if (!disposed) setMaximized(value)
      }).catch(failure => logWindowFailure("isMaximized", failure))
    }
    void window.onResized(refresh).then(stop => {
      if (disposed) stop()
      else {
        unlisten = stop
        refresh()
      }
    }).catch(failure => logWindowFailure("onResized", failure))
    return () => { disposed = true; unlisten?.() }
  }, [])

  const run = (action: "minimize" | "toggleMaximize" | "close") => {
    void getCurrentWindow()[action]().catch(failure => logWindowFailure(action, failure))
  }
  return <div className="window-controls">
    <button type="button" aria-label={t("最小化")} title={t("最小化")} onClick={() => run("minimize")}><Minus aria-hidden="true" size={12} /></button>
    <button type="button" aria-label={t(maximized ? "元に戻す" : "最大化")} title={t(maximized ? "元に戻す" : "最大化")} onClick={() => run("toggleMaximize")}>{maximized ? <Copy aria-hidden="true" size={12} /> : <Square aria-hidden="true" size={12} />}</button>
    <button type="button" aria-label={t("閉じる")} title={t("閉じる")} className="window-close" onClick={() => run("close")}><X aria-hidden="true" size={14} /></button>
  </div>
}
