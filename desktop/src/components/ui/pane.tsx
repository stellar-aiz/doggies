import type { ComponentProps } from 'react'
import { PanelLeft, PanelLeftClose, PanelRight, PanelRightClose } from 'lucide-react'
import { usePaneLayout } from '@/hooks/pane-layout-provider'
import { PANE_DEFINITIONS, type PaneId } from '@/lib/pane-layout'
import { cn } from '@/lib/utils'
import { translate as uiT } from '@/lib/i18n'
import { useUiTranslation } from '@/hooks/useUiTranslation'
import { Button } from '@/components/ui/button'
import { PaneResizeHandle } from '@/components/ui/pane-resize-handle'

/** Shared column structure; content and its lifetime remain with the caller. */
export function PaneFrame({ paneId, children, className, ...props }: ComponentProps<'div'> & { paneId: PaneId }) {
  const { widths, visible } = usePaneLayout()
  const right = PANE_DEFINITIONS[paneId].side === 'right'
  return <>
    {visible[paneId] && right && <PaneResizeHandle paneId={paneId} />}
    <div {...props} id={`pane-${paneId}`} data-pane={paneId} style={{ ...props.style, width: widths[paneId], display: visible[paneId] ? undefined : "none" }} className={cn('flex min-h-0 shrink-0 flex-col overflow-hidden', className)}>
      {children}
    </div>
    {visible[paneId] && !right && <PaneResizeHandle paneId={paneId} />}
  </>
}
/** A display boundary, independent of pane width/state and chat following. Ref targets the scroll DOM. */
export function ScrollViewport({ as: Tag = 'div', axis = 'y', className, ...props }: ComponentProps<'div'> & { as?: 'div' | 'nav'; axis?: 'x' | 'y' | 'both' }) {
  return <Tag {...props} data-scroll-viewport={axis} className={cn('min-h-0 min-w-0 flex-1 overscroll-y-none', axis === 'both' ? 'overflow-auto' : axis === 'x' ? 'overflow-x-auto overflow-y-hidden' : 'overflow-x-hidden overflow-y-auto', className)} />
}
/** Exactly one scroll DOM; natural-width rows can grow without truncating the rail. */
export function PaneViewport({ paneId, children, ...props }: ComponentProps<typeof ScrollViewport> & { paneId: PaneId }) {
  return <ScrollViewport {...props} axis="both" data-pane-viewport={paneId}>
    {PANE_DEFINITIONS[paneId].scroll === 'natural' ? <div className="min-w-max space-y-0.5">{children}</div> : children}
  </ScrollViewport>
}
export function PaneToggle({ paneId, title, onClick, ...props }: ComponentProps<typeof Button> & { paneId: PaneId }) {
  useUiTranslation()
  const layout = usePaneLayout()
  const mobileNavigation = paneId === 'project-navigation' && layout.isMobile
  const open = mobileNavigation ? layout.mobileOpen : layout.opened[paneId]
  const right = PANE_DEFINITIONS[paneId].side === 'right'
  const Icon = right ? open ? PanelRightClose : PanelRight : open ? PanelLeftClose : PanelLeft
  const label = title ?? `${uiT(PANE_DEFINITIONS[paneId].label)} ${uiT('Toggle Sidebar')}`
  return <Button variant="ghost" size="icon" {...props} title={label} aria-label={label} aria-expanded={open} aria-controls={`pane-${paneId}`} onClick={event => {
    onClick?.(event)
    if (event.defaultPrevented) return
    if (mobileNavigation) layout.setMobileOpen(value => !value)
    else layout.setOpen(paneId, value => !value)
  }}><Icon className="h-4 w-4" /></Button>
}
