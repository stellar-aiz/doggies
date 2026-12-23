import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useIsMobile } from '@/hooks/use-mobile'
import { recordAppDiagnostic } from '@/lib/app-log'
import { calculatePaneLayout, clampPaneWidth, defaultPaneOpen, defaultPaneWidths, paneMaximum, parsePaneWidths, serializePaneWidths, PANE_IDS, PANE_STORAGE_KEY, type PaneId, type PaneVisibility, type PaneWidths } from '@/lib/pane-layout'

const PaneLayoutContext = createContext<ReturnType<typeof usePaneLayoutState> | null>(null)
// 会話側は表示可否の登録関数と一覧の開閉だけを使う。幅の変化で会話全体を描き直さない。
const AvailabilityContext = createContext<ReturnType<typeof usePaneLayoutState>['availability'] | null>(null)
const SessionListOpenContext = createContext<boolean | null>(null)
function usePaneLayoutState() {
  const [restored] = useState(() => {
    try { return { ...parsePaneWidths(window.localStorage.getItem(PANE_STORAGE_KEY)), failed: false } }
    catch { return { widths: defaultPaneWidths(), valid: false, failed: true } }
  })
  const [preferred, setPreferred] = useState(restored.widths)
  const preferredRef = useRef(preferred)
  const [opened, setOpened] = useState(defaultPaneOpen)
  const [mobileOpen, setMobileOpened] = useState(false)
  const setMobileOpen = useCallback((value: boolean | ((open: boolean) => boolean)) => {
    setMobileOpened(value)
    recordAppDiagnostic({ event: 'pane_layout', pane_id: 'project-navigation', pane_mode: 'mobile', pane_action: typeof value === 'function' ? 'toggle' : value ? 'open' : 'close' })
  }, [])
  const isMobile = useIsMobile()
  const [available, setAvailable] = useState<PaneVisibility>({ 'project-navigation': true, 'project-tree': true, 'session-list': false, 'minutes-list': false })
  const [container, setContainer] = useState(1280)
  const [drag, setDrag] = useState<{ id: PaneId; before: PaneWidths; fixed: PaneWidths } | null>(null)
  const visible = useMemo(() => Object.fromEntries(PANE_IDS.map(id => [id, !isMobile && opened[id] && available[id]])) as PaneVisibility, [isMobile, opened, available])
  // Available but closed: the pane leaves a strip in its place (Issue #354).
  const strip = useMemo(() => Object.fromEntries(PANE_IDS.map(id => [id, !isMobile && !opened[id] && available[id]])) as PaneVisibility, [isMobile, opened, available])
  const calculated = useMemo(() => calculatePaneLayout(container, preferred, visible, strip), [container, preferred, visible, strip])
  // Freeze neighbouring displayed widths throughout a pointer transaction.
  const widths = drag ? { ...drag.fixed, [drag.id]: Math.min(preferred[drag.id], paneMaximum(drag.id, container, drag.fixed, visible, strip)) } : calculated.widths
  const maximum = (id: PaneId) => paneMaximum(id, container, widths, visible, strip)
  const write = useCallback((next: PaneWidths) => {
    preferredRef.current = next
    setPreferred(next)
  }, [])
  const persist = useCallback((next: PaneWidths) => {
    try { window.localStorage.setItem(PANE_STORAGE_KEY, serializePaneWidths(next)) }
    catch { recordAppDiagnostic({ event: 'pane_layout', pane_action: 'storage_write_failed' }) }
  }, [])
  const setWidth = useCallback((id: PaneId, value: number, commit = true, reset = false) => {
    const next = { ...preferredRef.current, [id]: clampPaneWidth(id, value) }
    write(next)
    if (commit) {
      persist(next)
      recordAppDiagnostic({ event: 'pane_layout', pane_id: id, pane_action: reset ? 'reset' : 'commit', width: next[id] })
    }
  }, [persist, write])
  const begin = (id: PaneId) => setDrag({ id, before: preferredRef.current, fixed: widths })
  const finish = useCallback((cancel: boolean) => {
    if (!drag) return
    if (cancel) write(drag.before)
    else persist(preferredRef.current)
    recordAppDiagnostic({ event: 'pane_layout', pane_id: drag.id, pane_action: cancel ? 'cancel' : 'commit', width: (cancel ? drag.before : preferredRef.current)[drag.id] })
    setDrag(null)
  }, [drag, write, persist])
  const setOpen = useCallback((id: PaneId, open: boolean | ((value: boolean) => boolean)) => {
    setOpened(previous => ({ ...previous, [id]: typeof open === 'function' ? open(previous[id]) : open }))
    recordAppDiagnostic({ event: 'pane_layout', pane_id: id, pane_mode: 'desktop', pane_action: typeof open === 'function' ? 'toggle' : open ? 'open' : 'close' })
  }, [])
  const availability = useCallback((id: PaneId, value: boolean) => setAvailable(previous => previous[id] === value ? previous : { ...previous, [id]: value }), [])
  useEffect(() => {
    recordAppDiagnostic({ event: 'pane_layout', pane_action: restored.failed ? 'storage_read_failed' : restored.valid ? 'restore' : 'restore_invalid' })
  }, [restored])
  useEffect(() => {
    if (drag) return
    for (const id of PANE_IDS) recordAppDiagnostic({ event: 'pane_layout', pane_id: id, pane_action: calculated.widths[id] && calculated.widths[id] !== preferred[id] ? 'clamp' : 'visibility', visible: visible[id], width: calculated.widths[id], preferred_width: preferred[id], container_width: Math.round(container) })
  }, [visible, calculated.widths, preferred, container, drag])
  return { preferred, opened, visible, strip, mobileOpen, setMobileOpen, isMobile, setContainer, widths, maximum, setWidth, begin, finish, setOpen, availability }
}
export function PaneLayoutProvider({ children }: { children: ReactNode }) {
  const value = usePaneLayoutState()
  return (
    <PaneLayoutContext.Provider value={value}>
      <AvailabilityContext.Provider value={value.availability}>
        <SessionListOpenContext.Provider value={value.opened['session-list']}>{children}</SessionListOpenContext.Provider>
      </AvailabilityContext.Provider>
    </PaneLayoutContext.Provider>
  )
}
// eslint-disable-next-line react-refresh/only-export-components
export function useSessionListOpen() {
  const open = useContext(SessionListOpenContext)
  if (open === null) throw new Error('PaneLayoutProvider is required')
  return open
}
// eslint-disable-next-line react-refresh/only-export-components
export function usePaneLayout() {
  const value = useContext(PaneLayoutContext)
  if (!value) throw new Error('PaneLayoutProvider is required')
  return value
}
/** Container measurement lives here; hidden tabs never supply the outer size. */
// eslint-disable-next-line react-refresh/only-export-components
export function usePaneContainer() {
  const { setContainer } = usePaneLayout()
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const node = ref.current
    if (!node) return
    const measure = () => { if (node.clientWidth > 0) setContainer(node.clientWidth) }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    return () => observer.disconnect()
  }, [setContainer])
  return ref
}
// eslint-disable-next-line react-refresh/only-export-components
export function usePaneAvailability(id: PaneId, available: boolean) {
  const availability = useContext(AvailabilityContext)
  if (!availability) throw new Error('PaneLayoutProvider is required')
  useEffect(() => { availability(id, available); return () => availability(id, false) }, [id, available, availability])
}
