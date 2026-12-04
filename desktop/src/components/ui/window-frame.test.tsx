// @vitest-environment jsdom
import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { WindowFrame } from './window-frame'
import { ScrollViewport } from './pane'

const diagnostics = vi.hoisted(() => vi.fn())
vi.mock('@/lib/app-log', () => ({ recordAppDiagnostic: diagnostics }))
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); diagnostics.mockClear() })

it('reports settled dimensions and abnormal root plus region metrics without customer text', () => {
  vi.useFakeTimers()
  const root = document.documentElement
  vi.spyOn(root, 'clientHeight', 'get').mockReturnValue(640)
  vi.spyOn(root, 'scrollHeight', 'get').mockReturnValue(800)
  render(<WindowFrame header="header"><ScrollViewport>customer-secret</ScrollViewport></WindowFrame>)
  act(() => vi.advanceTimersByTime(151))
  expect(diagnostics).toHaveBeenCalledWith(expect.objectContaining({ event: 'window_layout', root_height: 800, viewport_height: 640, overflow: true }))
  expect(diagnostics).toHaveBeenCalledWith(expect.objectContaining({ event: 'window_layout', region_index: 0, scroll_height: 0 }))
  expect(JSON.stringify(diagnostics.mock.calls)).not.toContain('customer-secret')
})

it('does not report normal pane scrolls and cancels pending measurements on unmount', () => {
  vi.useFakeTimers()
  const view = render(<WindowFrame><ScrollViewport>body</ScrollViewport></WindowFrame>)
  act(() => vi.advanceTimersByTime(151))
  diagnostics.mockClear()
  fireEvent.scroll(view.container.querySelector('[data-scroll-viewport]')!)
  act(() => vi.advanceTimersByTime(1000))
  expect(diagnostics).not.toHaveBeenCalled()
  view.unmount()
  act(() => vi.advanceTimersByTime(1000))
  expect(diagnostics).not.toHaveBeenCalled()
})
