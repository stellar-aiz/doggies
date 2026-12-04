import { useEffect, useRef, type ComponentProps, type ReactNode } from 'react'
import { recordAppDiagnostic } from '@/lib/app-log'
import { cn } from '@/lib/utils'

/** Renderer boundary. Only this component owns viewport height; children use remaining space. */
export function WindowFrame({ header, children, className, ...props }: ComponentProps<'div'> & { header?: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const node = ref.current
    if (!node) return
    let timer: ReturnType<typeof setTimeout>
    const measure = () => {
      const root = document.documentElement
      const scrolling = document.scrollingElement ?? root
      const overflow = scrolling.scrollHeight > root.clientHeight + 1 || scrolling.scrollWidth > root.clientWidth + 1 || scrolling.scrollTop !== 0 || scrolling.scrollLeft !== 0
      recordAppDiagnostic({
        event: 'window_layout',
        width: node.clientWidth, height: node.clientHeight,
        viewport_width: root.clientWidth, viewport_height: root.clientHeight,
        root_width: scrolling.scrollWidth, root_height: scrolling.scrollHeight,
        scroll_x: Math.round(scrolling.scrollLeft), scroll_y: Math.round(scrolling.scrollTop),
        overflow,
      })
      if (overflow) node.querySelectorAll<HTMLElement>('[data-scroll-viewport]').forEach((region, region_index) => {
        recordAppDiagnostic({ event: 'window_layout', region_index, width: region.clientWidth, height: region.clientHeight,
          scroll_width: region.scrollWidth, scroll_height: region.scrollHeight,
          scroll_x: Math.round(region.scrollLeft), scroll_y: Math.round(region.scrollTop), overflow })
      })
    }
    const schedule = () => { clearTimeout(timer); timer = setTimeout(measure, 150) }
    const observer = new ResizeObserver(schedule)
    observer.observe(node)
    // Root scroll reports only a boundary violation, never normal pane scrolling or each wheel.
    const checkBoundary = () => {
      if (window.scrollX || window.scrollY) schedule()
    }
    window.addEventListener('scroll', checkBoundary)
    schedule()
    return () => { clearTimeout(timer); observer.disconnect(); window.removeEventListener('scroll', checkBoundary) }
  }, [])
  return <div {...props} ref={ref} data-window-frame="" className={cn('flex h-dvh min-h-0 min-w-0 flex-col overflow-hidden', className)}>
    {header != null && <div className="shrink-0" data-window-header="">{header}</div>}
    <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-window-body="">{children}</div>
  </div>
}
