import { useEffect, useRef } from "react"

const IME_ESCAPE_GUARD_MS = 50
const OPEN_OVERLAY = '[data-slot="dialog-content"][data-state="open"], [data-slot="alert-dialog-content"][data-state="open"], [role="menu"][data-state="open"]'

/** Escape in a modal also needs the WKWebView compositionend grace period. */
export function useEscapeImeGuard() {
  const composing = useRef(false)
  const compositionEndedAt = useRef(-Infinity)
  return {
    handlers: {
      onCompositionStart: () => { composing.current = true },
      onCompositionEnd: () => { composing.current = false; compositionEndedAt.current = Date.now() },
    },
    fromIme: (event: KeyboardEvent) =>
      event.isComposing || composing.current || Date.now() - compositionEndedAt.current < IME_ESCAPE_GUARD_MS,
  }
}

/** The visible stop action owns Escape; dialogs and pointer gestures keep their own Escape first. */
export function useStopOnEscape(enabled: boolean, onStop: () => void, runKey?: string) {
  const stopRef = useRef(onStop)
  const requestedRef = useRef(false)
  useEffect(() => { stopRef.current = onStop })
  useEffect(() => { requestedRef.current = false }, [enabled, runKey])

  useEffect(() => {
    if (!enabled) return
    let listening = true
    let composing = false
    let compositionEndedAt = -Infinity
    const onCompositionStart = () => { composing = true }
    const onCompositionEnd = () => { composing = false; compositionEndedAt = Date.now() }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.repeat || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
          event.isComposing || composing || Date.now() - compositionEndedAt < IME_ESCAPE_GUARD_MS ||
          event.defaultPrevented || requestedRef.current || document.querySelector(OPEN_OVERLAY)) return
      // The resize handle also listens on window. Inspect the final event state after every listener ran.
      queueMicrotask(() => {
        if (!listening || event.defaultPrevented || requestedRef.current) return
        requestedRef.current = true
        stopRef.current()
      })
    }
    window.addEventListener("compositionstart", onCompositionStart)
    window.addEventListener("compositionend", onCompositionEnd)
    window.addEventListener("keydown", onKeyDown)
    return () => {
      listening = false
      window.removeEventListener("compositionstart", onCompositionStart)
      window.removeEventListener("compositionend", onCompositionEnd)
      window.removeEventListener("keydown", onKeyDown)
    }
  }, [enabled])
}
