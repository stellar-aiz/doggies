import type { ComponentProps } from 'react'
import { PanelLeft, PanelLeftClose, PanelRight, PanelRightClose } from 'lucide-react'
import { usePaneLayout } from '@/hooks/pane-layout-provider'
import { PANE_DEFINITIONS, PANE_STRIP_WIDTH, type PaneId } from '@/lib/pane-layout'
import { cn } from '@/lib/utils'
import { translate as uiT } from '@/lib/i18n'
import { useUiTranslation } from '@/hooks/useUiTranslation'
import { Button, buttonVariants } from '@/components/ui/button'
import { PaneResizeHandle } from '@/components/ui/pane-resize-handle'

/**
 * Shared column structure. Callers always render it; content stays with the caller.
 * A closed but available pane leaves a strip in its place, and the pane definition's `whileClosed` decides
 * whether the content stays mounted (hidden) or is not rendered while closed (Issue #354).
 */
export function PaneFrame({ paneId, children, className, ...props }: ComponentProps<'div'> & { paneId: PaneId }) {
  const { widths, visible, strip, opened } = usePaneLayout()
  const right = PANE_DEFINITIONS[paneId].side === 'right'
  const mounted = opened[paneId] || PANE_DEFINITIONS[paneId].whileClosed === 'keep'
  return <>
    {strip[paneId] && <PaneStrip paneId={paneId} />}
    {visible[paneId] && right && <PaneResizeHandle paneId={paneId} />}
    <div {...props} id={`pane-${paneId}`} data-pane={paneId} style={{ ...props.style, width: widths[paneId], display: visible[paneId] ? undefined : "none" }} className={cn('flex min-h-0 shrink-0 flex-col overflow-hidden', className)}>
      {mounted && children}
    </div>
    {visible[paneId] && !right && <PaneResizeHandle paneId={paneId} />}
  </>
}
/** Reopens a closed pane at its previous width; recorded as `open` rather than `toggle`. */
function PaneStrip({ paneId }: { paneId: PaneId }) {
  useUiTranslation()
  const { setOpen } = usePaneLayout()
  const right = PANE_DEFINITIONS[paneId].side === 'right'
  const label = uiT(PANE_DEFINITIONS[paneId].openLabel)
  return <button type="button" data-pane-strip={paneId} title={label} aria-label={label} aria-expanded={false} onClick={() => setOpen(paneId, true)} style={{ width: PANE_STRIP_WIDTH }}
    className={cn('group flex shrink-0 cursor-pointer justify-center border-sidebar-border bg-sidebar pt-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring', right ? 'border-l' : 'border-r')}>
    <span className={cn(buttonVariants({ variant: 'ghost', size: 'icon-sm' }), 'group-hover:bg-accent group-hover:text-accent-foreground dark:group-hover:bg-accent/50')}><PaneToggleIcon paneId={paneId} open={false} /></span>
  </button>
}
/** The header toggle and the closed strip draw the same icon, so closing a pane leaves the icon in place (Issue #359). */
function PaneToggleIcon({ paneId, open }: { paneId: PaneId; open: boolean }) {
  const Icon = PANE_DEFINITIONS[paneId].side === 'right' ? open ? PanelRightClose : PanelRight : open ? PanelLeftClose : PanelLeft
  return <Icon className="h-4 w-4" />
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
/** The header toggle decides its own 32px frame (`icon-sm`); the closed strip draws the same frame (Issue #359). */
export function PaneToggle({ paneId, title, onClick, ...props }: ComponentProps<typeof Button> & { paneId: PaneId }) {
  useUiTranslation()
  const layout = usePaneLayout()
  const mobileNavigation = paneId === 'project-navigation' && layout.isMobile
  const open = mobileNavigation ? layout.mobileOpen : layout.opened[paneId]
  const label = title ?? `${uiT(PANE_DEFINITIONS[paneId].label)} ${uiT('Toggle Sidebar')}`
  return <Button variant="ghost" size="icon-sm" {...props} title={label} aria-label={label} aria-expanded={open} aria-controls={`pane-${paneId}`} onClick={event => {
    onClick?.(event)
    if (event.defaultPrevented) return
    if (mobileNavigation) layout.setMobileOpen(value => !value)
    else layout.setOpen(paneId, value => !value)
  }}><PaneToggleIcon paneId={paneId} open={open} /></Button>
}
