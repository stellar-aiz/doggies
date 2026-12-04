import { useEffect, useRef } from 'react'
import { usePaneLayout } from '@/hooks/pane-layout-provider'
import { PANE_HANDLE_WIDTH, PANE_DEFINITIONS, keyboardWidth } from '@/lib/pane-layout'
import type { PaneId } from '@/lib/pane-layout'
import { translate as uiT } from '@/lib/i18n'
import { useUiTranslation } from '@/hooks/useUiTranslation'

/** A resizable column's handle state; the owner keeps the width, this keeps the gesture. */
type ResizeHandleProps = {
  label: string
  controls: string
  /** Where the resized column sits relative to the handle. */
  side: 'left' | 'right'
  value: number
  min: number
  max: number
  initial: number
  /** Disables and aborts an active gesture when the column is hidden. */
  active?: boolean
  onBegin: () => void
  onWidth: (width: number, commit: boolean, reset?: boolean) => void
  onFinish: (cancel: boolean) => void
  /** Resolved at gesture start, so callers may measure their container then. */
  maxAtStart?: () => number
}

/** The only pointer owner. Each gesture is an abortable transaction. */
export function ResizeHandle({ label, controls, side, value, min, max, initial, active = true, onBegin, onWidth, onFinish, maxAtStart, ...data }: ResizeHandleProps & Record<`data-${string}`, string>) {
  const latest = useRef({ onFinish })
  useEffect(() => { latest.current = { onFinish } })
  const gesture = useRef<{ pointer: number; x: number; width: number; max: number; node: HTMLDivElement; selection: string } | null>(null)
  const end = (cancel: boolean) => {
    const current = gesture.current
    if (!current) return
    gesture.current = null
    document.body.style.userSelect = current.selection
    latest.current.onFinish(cancel)
    if (current.node.hasPointerCapture?.(current.pointer)) current.node.releasePointerCapture(current.pointer)
  }
  const endRef = useRef(end)
  useEffect(() => { endRef.current = end })
  useEffect(() => {
    if (!active) endRef.current(true)
    // Capture on window so a dialog's own Escape handling never sees the gesture's Escape (#3106).
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && gesture.current) { event.preventDefault(); event.stopPropagation(); endRef.current(true) }
    }
    window.addEventListener('keydown', escape, true)
    return () => { window.removeEventListener('keydown', escape, true); endRef.current(true) }
  }, [active])
  const definition = { initial, min, side }
  return <div
    role="separator" aria-orientation="vertical" aria-label={label}
    aria-controls={controls} aria-valuenow={value}
    aria-valuemin={min} aria-valuemax={max} tabIndex={0}
    {...data}
    // Overlap the boundary without reserving a column or clipping the hit area in PaneFrame.
    style={{ width: PANE_HANDLE_WIDTH, marginInline: -PANE_HANDLE_WIDTH / 2 }}
    className="relative z-20 shrink-0 cursor-col-resize touch-none bg-transparent outline-none after:pointer-events-none after:absolute after:inset-y-0 after:w-px data-[side=left]:after:right-1/2 data-[side=right]:after:left-1/2 after:bg-transparent hover:after:bg-muted-foreground/25 focus-visible:after:bg-primary/60"
    data-side={side}
    onPointerDown={event => {
      if (event.button !== 0 || gesture.current) return
      event.preventDefault()
      event.currentTarget.focus()
      const limit = maxAtStart?.() ?? max
      // A saved width wider than the current limit is displayed at the limit; start from what is shown.
      gesture.current = { pointer: event.pointerId, x: event.clientX, width: Math.min(value, limit), max: limit, node: event.currentTarget, selection: document.body.style.userSelect }
      onBegin()
      event.currentTarget.setPointerCapture(event.pointerId)
      document.body.style.userSelect = 'none'
    }}
    onPointerMove={event => {
      const current = gesture.current
      if (!current || event.pointerId !== current.pointer) return
      const delta = (event.clientX - current.x) * (side === 'left' ? 1 : -1)
      onWidth(Math.max(min, Math.min(current.max, current.width + delta)), false)
    }}
    onPointerUp={event => { if (gesture.current?.pointer === event.pointerId) end(false) }}
    onPointerCancel={() => end(true)} onLostPointerCapture={() => end(true)}
    onDoubleClick={() => onWidth(initial, true, true)}
    onKeyDown={event => {
      if (gesture.current) return
      const limit = maxAtStart?.() ?? max
      const next = keyboardWidth(definition, event.key, event.shiftKey, Math.min(value, limit), limit)
      if (next === null) return
      event.preventDefault()
      onWidth(next, true, event.key === 'Enter')
    }}
  />
}

export function PaneResizeHandle({ paneId }: { paneId: PaneId }) {
  useUiTranslation()
  const layout = usePaneLayout()
  const definition = PANE_DEFINITIONS[paneId]
  return <ResizeHandle
    label={uiT(definition.label)} controls={`pane-${paneId}`} side={definition.side}
    value={layout.widths[paneId]} min={definition.min} max={layout.maximum(paneId)} initial={definition.initial}
    active={layout.visible[paneId]} data-pane-handle={paneId}
    onBegin={() => layout.begin(paneId)}
    onWidth={(width, commit, reset) => layout.setWidth(paneId, width, commit, reset)}
    onFinish={cancel => layout.finish(cancel)}
  />
}
