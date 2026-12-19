// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { createRef, useEffect } from 'react'
import { PaneLayoutProvider, usePaneAvailability, usePaneLayout } from '@/hooks/pane-layout-provider'
import { ScrollViewport, PaneFrame, PaneToggle, PaneViewport } from './pane'
import { SidebarProvider, SidebarTrigger } from './sidebar'
import { calculatePaneLayout, defaultPaneWidths, minimumCenterWidth, paneMaximum, PANE_BODY_MIN, PANE_DEFINITIONS, PANE_IDS, PANE_STORAGE_KEY, PANE_STRIP_WIDTH, type PaneId, type PaneVisibility } from '@/lib/pane-layout'
const diagnostics = vi.hoisted(() => vi.fn())
vi.mock('@/lib/app-log', () => ({ recordAppDiagnostic: diagnostics }))
let layout: ReturnType<typeof usePaneLayout>
function Harness({ id = 'session-list', available = true, mounted = true }: { id?: PaneId; available?: boolean; mounted?: boolean }) {
  const current = usePaneLayout()
  useEffect(() => { layout = current })
  usePaneAvailability(id, available)
  return <><output data-testid="preferences">{JSON.stringify(current.preferred)}</output><PaneToggle paneId={id} title="toggle" />{mounted && <PaneFrame paneId={id}><div className="shrink-0">header</div><PaneViewport paneId={id}>long content</PaneViewport><div className="shrink-0">footer</div></PaneFrame>}</>
}
const handle = () => screen.getByRole('separator')
const width = () => Number(handle().getAttribute('aria-valuenow'))
beforeEach(() => {
  const data = new Map<string, string>()
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: vi.fn((key: string) => data.get(key) ?? null), setItem: vi.fn((key: string, value: string) => { data.set(key, value) }), clear: () => data.clear() } })
  diagnostics.mockClear()
  // jsdom lacks pointer capture and PointerEvent; preserve pointer identity in gesture tests.
  vi.stubGlobal('PointerEvent', MouseEvent)
  Element.prototype.setPointerCapture = vi.fn()
  Element.prototype.hasPointerCapture = vi.fn(() => true)
  Element.prototype.releasePointerCapture = vi.fn()
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); document.body.style.userSelect = '' })
it.each(PANE_IDS)('shares open/close, ARIA and viewport for %s', id => {
  render(<PaneLayoutProvider><Harness id={id} /></PaneLayoutProvider>)
  expect(handle().getAttribute('aria-orientation')).toBe('vertical')
  expect(handle().getAttribute('aria-controls')).toBe(`pane-${id}`)
  expect(handle().getAttribute('aria-valuemin')).toBe(id === 'project-tree' ? '200' : '160')
  fireEvent.click(screen.getByTitle('toggle'))
  expect(screen.queryByRole('separator')).toBeNull()
  expect(screen.getByTitle('toggle').getAttribute('aria-expanded')).toBe('false')
  fireEvent.click(screen.getByTitle('toggle'))
  expect(handle()).toBeTruthy()
})
it.each(PANE_IDS)('keyboard signs, modifiers, limits and reset %s', id => {
  render(<PaneLayoutProvider><Harness id={id} /></PaneLayoutProvider>)
  const initial = width()
  fireEvent.keyDown(handle(), { key: 'ArrowRight' })
  expect(width()).toBe(initial + (id === 'project-tree' ? -10 : 10))
  fireEvent.keyDown(handle(), { key: 'ArrowLeft', shiftKey: true })
  expect(width()).toBe(initial + (id === 'project-tree' ? 30 : -30))
  fireEvent.keyDown(handle(), { key: 'Home' })
  expect(width()).toBe(id === 'project-tree' ? 200 : 160)
  fireEvent.keyDown(handle(), { key: 'End' })
  expect(width()).toBe(Number(handle().getAttribute('aria-valuemax')))
  fireEvent.keyDown(handle(), { key: 'Enter' })
  expect(width()).toBe(initial)
  fireEvent.keyDown(handle(), { key: 'ArrowLeft' })
  fireEvent.doubleClick(handle())
  expect(width()).toBe(initial)
})
describe('abortable pointer transactions', () => {
  it('captures, freezes neighbours, commits only on pointerup outside', () => {
    render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
    const store = vi.spyOn(window.localStorage, 'setItem')
    const otherWidths = { ...layout.widths }
    const beforeLogs = diagnostics.mock.calls.length
    fireEvent.pointerDown(handle(), { clientX: 500, button: 0 })
    expect(document.body.style.userSelect).toBe('none')
    fireEvent.pointerMove(handle(), { clientX: 600 })
    expect(width()).toBe(324)
    expect(layout.widths['project-tree']).toBe(otherWidths['project-tree'])
    expect(layout.widths['project-navigation']).toBe(otherWidths['project-navigation'])
    expect(store).not.toHaveBeenCalled()
    expect(diagnostics.mock.calls.length).toBe(beforeLogs)
    fireEvent.pointerUp(handle(), { clientX: 600 })
    expect(store).toHaveBeenCalledTimes(1)
    expect(JSON.parse(window.localStorage.getItem(PANE_STORAGE_KEY)!).widths['session-list']).toBe(324)
    expect(document.body.style.userSelect).toBe('')
    expect(Element.prototype.releasePointerCapture).toHaveBeenCalled()
  })
  it.each(['Escape', 'pointerCancel', 'lostPointerCapture', 'hidden', 'unmount'])('rolls back on %s and leaves no selection suppression', reason => {
    const view = render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
    const store = vi.spyOn(window.localStorage, 'setItem')
    document.body.style.userSelect = 'text'
    fireEvent.pointerDown(handle(), { clientX: 500, button: 0 })
    fireEvent.pointerMove(handle(), { clientX: 600 })
    expect(width()).toBe(324)
    if (reason === 'Escape') fireEvent.keyDown(window, { key: 'Escape' })
    if (reason === 'pointerCancel') fireEvent.pointerCancel(handle())
    if (reason === 'lostPointerCapture') fireEvent.lostPointerCapture(handle())
    if (reason === 'hidden') view.rerender(<PaneLayoutProvider><Harness available={false} /></PaneLayoutProvider>)
    if (reason === 'unmount') view.rerender(<PaneLayoutProvider><Harness mounted={false} /></PaneLayoutProvider>)
    expect(layout.preferred['session-list']).toBe(224)
    expect(document.body.style.userSelect).toBe('text')
    expect(store).not.toHaveBeenCalled()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(document.body.style.userSelect).toBe('text')
  })
})
it('keeps desired width/open across availability, mobile Sheet, and fresh mount', () => {
  const view = render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
  fireEvent.keyDown(handle(), { key: 'ArrowRight' })
  view.rerender(<PaneLayoutProvider><Harness available={false} /></PaneLayoutProvider>)
  expect(layout.opened['session-list']).toBe(true)
  expect(layout.preferred['session-list']).toBe(234)
  act(() => layout.setMobileOpen(true))
  expect(layout.opened['project-navigation']).toBe(true)
  view.rerender(<PaneLayoutProvider><Harness available /></PaneLayoutProvider>)
  expect(width()).toBe(234)
  fireEvent.click(screen.getByTitle('toggle'))
  view.unmount()
  render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
  expect(width()).toBe(234)
  expect(layout.opened['session-list']).toBe(true)
})
it('recovers from throwing storage while operations remain usable', () => {
  vi.spyOn(window.localStorage, 'getItem').mockImplementation(() => { throw Error('customer-secret') })
  const store = vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => { throw Error('customer-secret') })
  render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
  fireEvent.keyDown(handle(), { key: 'ArrowRight' })
  expect(width()).toBe(234)
  expect(store).toHaveBeenCalledTimes(1)
  expect(JSON.stringify(diagnostics.mock.calls)).not.toContain('customer-secret')
  expect(diagnostics).toHaveBeenCalledWith({ event: 'pane_layout', pane_action: 'storage_read_failed' })
  expect(diagnostics).toHaveBeenCalledWith({ event: 'pane_layout', pane_action: 'storage_write_failed' })
})
it('has one scroll DOM, forwards nav/aria/ref, and keeps header/footer outside', () => {
  const ref = createRef<HTMLDivElement>()
  render(<PaneLayoutProvider><Harness /><PaneViewport paneId="session-list" as="nav" aria-label="history" ref={ref}>rows</PaneViewport></PaneLayoutProvider>)
  expect(ref.current).toBe(screen.getByRole('navigation', { name: 'history' }))
  expect(ref.current?.className).toContain('overflow-auto')
  expect(ref.current?.querySelectorAll('[data-pane-viewport]').length).toBe(0)
  expect(screen.getByText('header').closest('[data-pane-viewport]')).toBeNull()
  expect(screen.getByText('footer').closest('[data-pane-viewport]')).toBeNull()
})
it('Cmd/Ctrl+B and all sidebar triggers use the same owner and no cookie', () => {
  function SidebarHarness() {
    const current = usePaneLayout()
  useEffect(() => { layout = current })
    return <SidebarProvider><SidebarTrigger /></SidebarProvider>
  }
  render(<PaneLayoutProvider><SidebarHarness /></PaneLayoutProvider>)
  fireEvent.keyDown(window, { key: 'b', metaKey: true })
  expect(layout.opened['project-navigation']).toBe(false)
  fireEvent.keyDown(window, { key: 'b', ctrlKey: true })
  expect(layout.opened['project-navigation']).toBe(true)
  fireEvent.click(screen.getByRole('button'))
  expect(layout.opened['project-navigation']).toBe(false)
  expect(document.cookie).toBe('')
})
it('constrains displayed widths on resize and reset while preserving preferences', () => {
  render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
  act(() => layout.setWidth('project-tree', 480))
  act(() => layout.setContainer(960))
  expect(layout.widths['project-tree']).toBe(200)
  expect(layout.preferred['project-tree']).toBe(480)
  expect(width()).toBe(224)
  fireEvent.keyDown(handle(), { key: 'Enter' })
  expect(layout.preferred['session-list']).toBe(224)
  expect(width()).toBe(224)
  act(() => layout.setContainer(1280))
  expect(width()).toBe(224)
  expect(layout.preferred['project-tree']).toBe(480)
})
it('mobile availability hides desktop panes without changing their intent', () => {
  let change = () => {}
  vi.spyOn(window, 'matchMedia').mockImplementation(() => ({ matches: false, media: '', onchange: null, addListener() {}, removeListener() {}, addEventListener: (_type: string, callback: unknown) => { change = callback as () => void }, removeEventListener() {}, dispatchEvent: () => true }))
  const originalWidth = window.innerWidth
  render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
  act(() => layout.setWidth('session-list', 300))
  act(() => { Object.defineProperty(window, 'innerWidth', { configurable: true, value: 700 }); change() })
  expect(screen.queryByRole('separator')).toBeNull()
  expect(layout.opened['session-list']).toBe(true)
  act(() => layout.setMobileOpen(true))
  expect(layout.opened['project-navigation']).toBe(true)
  act(() => { Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth }); change() })
  expect(width()).toBe(300)
})
it('availability changes preserve mounted viewport state just like hidden dog tabs', () => {
  const view = render(<PaneLayoutProvider><Harness /></PaneLayoutProvider>)
  const node = view.container.querySelector('[data-pane-viewport]')!
  node.scrollLeft = 500
  view.rerender(<PaneLayoutProvider><Harness available={false} /></PaneLayoutProvider>)
  expect(view.container.querySelector('[data-pane-viewport]')).toBe(node)
  view.rerender(<PaneLayoutProvider><Harness available /></PaneLayoutProvider>)
  expect(view.container.querySelector('[data-pane-viewport]')).toBe(node)
  expect(node.scrollLeft).toBe(500)
})

it('scroll boundaries work without a pane provider and forward callback refs to the actual DOM', () => {
  const ref = vi.fn()
  const view = render(<ScrollViewport ref={ref} as="nav" aria-label="body" axis="both">content</ScrollViewport>)
  const node = screen.getByRole('navigation', { name: 'body' })
  expect(ref).toHaveBeenCalledWith(node)
  expect(node.dataset.scrollViewport).toBe('both')
  expect(node.className).toContain('overscroll-y-none')
  view.unmount()
  expect(ref.mock.calls.at(-1)?.[0]).toBeNull()
})

// Issue #354: a closed but available pane leaves a strip in its place to reopen it.
describe('closed pane strip (Issue #354)', () => {
  const strip = (id: PaneId) => document.querySelector(`[data-pane-strip="${id}"]`) as HTMLButtonElement | null
  it.each(PANE_IDS)('closing %s leaves a labelled strip that reopens at the previous width and logs open', id => {
    render(<PaneLayoutProvider><Harness id={id} /></PaneLayoutProvider>)
    fireEvent.keyDown(handle(), { key: 'Home' })
    const before = width()
    expect(strip(id)).toBeNull()
    fireEvent.click(screen.getByTitle('toggle'))
    expect(strip(id)?.getAttribute('aria-label')).toBe(PANE_DEFINITIONS[id].openLabel)
    expect(strip(id)?.title).toBe(PANE_DEFINITIONS[id].openLabel)
    diagnostics.mockClear()
    fireEvent.click(strip(id)!)
    expect(strip(id)).toBeNull()
    expect(width()).toBe(before)
    expect(diagnostics).toHaveBeenCalledWith({ event: 'pane_layout', pane_id: id, pane_mode: 'desktop', pane_action: 'open' })
  })
  // Issue #359: the strip keeps the header toggle's closed-state icon at the same size, not a chevron.
  it.each(PANE_IDS)('the %s strip is 40px and draws the closed-state toggle icon in a 32px frame', id => {
    render(<PaneLayoutProvider><Harness id={id} /></PaneLayoutProvider>)
    // The header toggle decides its own 32px frame; callers do not pass a size.
    expect(screen.getByTitle('toggle').classList.contains('size-8')).toBe(true)
    fireEvent.click(screen.getByTitle('toggle'))
    expect(strip(id)?.style.width).toBe('40px')
    const icon = strip(id)!.querySelector('svg')!
    expect(icon.classList.contains(PANE_DEFINITIONS[id].side === 'right' ? 'lucide-panel-right' : 'lucide-panel-left')).toBe(true)
    expect(icon.classList.contains('h-4')).toBe(true)
    expect(icon.parentElement?.classList.contains('size-8')).toBe(true)
    expect(strip(id)!.querySelector('[class*="lucide-chevron"]')).toBeNull()
  })
  it('strips are buttons, so keyboard focus plus Enter/Space reopens', () => {
    render(<PaneLayoutProvider><Harness id="project-tree" /></PaneLayoutProvider>)
    fireEvent.click(screen.getByTitle('toggle'))
    expect(strip('project-tree')?.tagName).toBe('BUTTON')
    expect(strip('project-tree')?.type).toBe('button')
    expect(strip('project-tree')?.tabIndex).toBe(0)
  })
  it('an empty frame still leaves the strip; unavailable panes (e.g. minutes during a meeting) leave none', () => {
    const view = render(<PaneLayoutProvider><Harness id="minutes-list" mounted={false} /><PaneFrame paneId="minutes-list" /></PaneLayoutProvider>)
    act(() => layout.setOpen('minutes-list', false))
    expect(strip('minutes-list')).not.toBeNull()
    view.rerender(<PaneLayoutProvider><Harness id="minutes-list" mounted={false} available={false} /><PaneFrame paneId="minutes-list" /></PaneLayoutProvider>)
    expect(strip('minutes-list')).toBeNull()
    expect(layout.strip['minutes-list']).toBe(false)
  })
  it('PaneFrame drops content of a closed "drop" pane and keeps a closed "keep" pane mounted', () => {
    const view = render(<PaneLayoutProvider><Harness id="project-tree" /></PaneLayoutProvider>)
    expect(PANE_DEFINITIONS['project-tree'].whileClosed).toBe('drop')
    fireEvent.click(screen.getByTitle('toggle'))
    expect(screen.queryByText('long content')).toBeNull()
    expect(strip('project-tree')).not.toBeNull()
    fireEvent.click(strip('project-tree')!)
    expect(screen.getByText('long content')).toBeTruthy()
    view.unmount()
    render(<PaneLayoutProvider><Harness id="project-navigation" /></PaneLayoutProvider>)
    expect(PANE_DEFINITIONS['project-navigation'].whileClosed).toBe('keep')
    const node = document.querySelector('[data-pane-viewport="project-navigation"]')
    fireEvent.click(screen.getByTitle('toggle'))
    expect(document.querySelector('[data-pane-viewport="project-navigation"]')).toBe(node)
  })
  it('mobile width shows no strip', () => {
    let change = () => {}
    vi.spyOn(window, 'matchMedia').mockImplementation(() => ({ matches: false, media: '', onchange: null, addListener() {}, removeListener() {}, addEventListener: (_type: string, callback: unknown) => { change = callback as () => void }, removeEventListener() {}, dispatchEvent: () => true }))
    const originalWidth = window.innerWidth
    render(<PaneLayoutProvider><Harness id="project-tree" /></PaneLayoutProvider>)
    fireEvent.click(screen.getByTitle('toggle'))
    expect(strip('project-tree')).not.toBeNull()
    act(() => { Object.defineProperty(window, 'innerWidth', { configurable: true, value: 700 }); change() })
    expect(strip('project-tree')).toBeNull()
    act(() => { Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth }); change() })
  })
  const set = (ids: PaneId[]) => Object.fromEntries(PANE_IDS.map(id => [id, ids.includes(id)])) as PaneVisibility
  it('layout counts strip widths and keeps the center at least PANE_BODY_MIN', () => {
    const preferred = defaultPaneWidths()
    const all = calculatePaneLayout(1280, preferred, set([]), set(['project-navigation', 'project-tree', 'session-list', 'minutes-list']))
    expect(all.body).toBe(1280 - 4 * PANE_STRIP_WIDTH)
    const some = calculatePaneLayout(1280, preferred, set(['project-navigation', 'session-list']), set(['project-tree']))
    expect(some.body).toBe(1280 - preferred['project-navigation'] - preferred['session-list'] - PANE_STRIP_WIDTH)
    expect(some.widths['project-tree']).toBe(0)
    for (const container of [400, 760, 900]) {
      const tight = calculatePaneLayout(container, { ...preferred, 'project-tree': 480 }, set(['project-navigation', 'project-tree']), set(['session-list']))
      expect(tight.body).toBeGreaterThanOrEqual(PANE_BODY_MIN)
      expect(tight.total - tight.body).toBe(tight.widths['project-navigation'] + tight.widths['project-tree'] + PANE_STRIP_WIDTH)
    }
    expect(paneMaximum('project-tree', 1000, preferred, set(['project-tree']), set(['project-navigation', 'session-list']))).toBe(Math.min(480, 1000 - 2 * PANE_STRIP_WIDTH - PANE_BODY_MIN))
    expect(minimumCenterWidth(set([]), set(['project-navigation', 'project-tree', 'session-list']))).toBe(PANE_BODY_MIN + PANE_STRIP_WIDTH)
  })
})
