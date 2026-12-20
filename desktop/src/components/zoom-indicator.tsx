import { useEffect, useState } from "react"
import { getCurrentWindow } from "@tauri-apps/api/window"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { appendAppLog } from "@/lib/app-log"

/** How long the readout stays after the last zoom change. */
export const ZOOM_INDICATOR_VISIBLE_MS = 1500

/**
 * Read-only zoom percentage of this window's WebView, shown briefly after each zoom change (#373).
 *
 * Zoom stays with the WebView (WebView2 natively, Tauri's polyfill on macOS/Linux), so
 * the percentage is read back rather than counted from key presses: both engines fold
 * page zoom into devicePixelRatio, and dividing by the OS scale factor leaves the zoom.
 * Zoom changes resize the CSS viewport, so `resize` is the only update trigger. The first
 * reading is only a baseline, and a new OS scale with the same zoom shows nothing.
 */
export function ZoomIndicator({ className = "" }: { className?: string }) {
  const { t } = useUiTranslation()
  const [percent, setPercent] = useState<number | null>(null)
  useEffect(() => {
    let disposed = false
    let lastRatio: number | undefined
    let lastPercent: number | undefined
    let hideTimer: ReturnType<typeof setTimeout> | undefined
    const refresh = () => {
      // Plain window resizes keep devicePixelRatio; skip the IPC round trip for them.
      const ratio = window.devicePixelRatio
      if (ratio === lastRatio) return
      lastRatio = ratio
      void getCurrentWindow().scaleFactor().then(scale => {
        if (disposed) return
        const next = Math.round((ratio / scale) * 100)
        const changed = lastPercent !== undefined && next !== lastPercent
        lastPercent = next
        if (!changed) return
        setPercent(next)
        clearTimeout(hideTimer)
        hideTimer = setTimeout(() => setPercent(null), ZOOM_INDICATOR_VISIBLE_MS)
      }).catch((failure: unknown) => {
        const detail = failure instanceof Error ? failure.message : String(failure)
        void appendAppLog(`[zoom-indicator] scaleFactor: ${detail}`).catch(() => {})
      })
    }
    refresh()
    window.addEventListener("resize", refresh)
    return () => {
      disposed = true
      clearTimeout(hideTimer)
      window.removeEventListener("resize", refresh)
    }
  }, [])
  if (percent === null) return null
  return <span className={`zoom-indicator ${className}`} title={t("表示倍率")} aria-label={`${t("表示倍率")} ${percent}%`} data-testid="zoom-indicator">{percent}%</span>
}
