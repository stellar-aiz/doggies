// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { invoke } from '@tauri-apps/api/core'
import { installNetworkDiagnostics, installRendererDiagnostics, recordAppDiagnostic } from './app-log'
vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn().mockResolvedValue(undefined) }))
afterEach(() => vi.clearAllMocks())

describe('#2414 renderer diagnostics', () => {
  it('records location class without exception, customer filename or rejection value', () => {
    const remove = installRendererDiagnostics()
    window.dispatchEvent(new ErrorEvent('error', { message: 'SECRET-meeting', error: new Error('SECRET-meeting'), filename: 'https://client-secret.example/secret.js', lineno: 42, colno: 7 }))
    const rejection = new Event('unhandledrejection')
    Object.defineProperty(rejection, 'reason', { value: { secret: 'SECRET-meeting' } })
    window.dispatchEvent(rejection)
    remove()
    const text = JSON.stringify(vi.mocked(invoke).mock.calls)
    expect(text).not.toContain('SECRET-meeting')
    expect(text).not.toContain('client-secret')
    expect(text).toContain('renderer_error')
    expect(text).toContain('external')
    expect(text).toContain('renderer_rejection')
    expect(text).toContain('opaque')
  })
  it('swallows sync and async writer failure without recursively recording', async () => {
    vi.mocked(invoke).mockRejectedValueOnce(new Error('failed-write'))
    recordAppDiagnostic({ event: 'renderer_error' })
    await Promise.resolve()
    vi.mocked(invoke).mockImplementationOnce(() => { throw new Error('sync-write') })
    expect(() => recordAppDiagnostic({ event: 'renderer_rejection' })).not.toThrow()
    expect(invoke).toHaveBeenCalledTimes(2)
  })
})

describe('#3103 network diagnostics', () => {
  it('records the state at install and each OS transition, and nothing after removal', () => {
    const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    const remove = installNetworkDiagnostics()
    online.mockReturnValue(true)
    window.dispatchEvent(new Event('online'))
    remove()
    window.dispatchEvent(new Event('offline'))
    online.mockRestore()
    expect(vi.mocked(invoke).mock.calls.map(([, args]) => (args as { message: string }).message)).toEqual([
      'desktop_lifecycle {"event":"network_status","online":false}',
      'desktop_lifecycle {"event":"network_status","online":true}',
    ])
  })
})
