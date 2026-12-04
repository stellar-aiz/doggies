import { afterEach, describe, expect, it, vi } from 'vitest'
import config from './vite.config'
import { readFileSync } from 'node:fs'
import JSON5 from 'json5'

afterEach(() => vi.unstubAllEnvs())

describe('compile-time build channel (#2518)', () => {
  it.each([
    ['serve', undefined, 'development'],
    ['build', undefined, 'stable'],
    ['build', 'development', 'development'],
    ['build', 'stable', 'stable'],
  ] as const)('%s with %s resolves to %s', async (command, input, expected) => {
    vi.stubEnv('DOGGIES_BUILD_CHANNEL', input)
    if (typeof config !== 'function') throw new Error('expected a configuration factory')
    const resolved = await config({ command, mode: 'test' })
    expect(resolved.define?.['import.meta.env.DOGGIES_BUILD_CHANNEL']).toBe(JSON.stringify(expected))
    // A broad env prefix could expose signing credentials to the renderer.
    expect(resolved.envPrefix).toEqual(['VITE_', 'TAURI_ENV_'])
  })

  it('rejects an invalid explicit channel instead of silently showing stable', () => {
    vi.stubEnv('DOGGIES_BUILD_CHANNEL', 'invalid')
    if (typeof config !== 'function') throw new Error('expected a configuration factory')
    expect(() => config({ command: 'build', mode: 'test' })).toThrow('DOGGIES_BUILD_CHANNEL must be development or stable')
  })
})

describe('Windows main window chrome (#2826)', () => {
  const read = (path: string) => JSON5.parse(readFileSync(new URL(path, import.meta.url), 'utf8'))

  it('keeps every main window setting when the Windows array replaces the base array', () => {
    const base = read('./src-tauri/tauri.conf.json5')
    const windows = read('./src-tauri/tauri.windows.conf.json')
    expect(windows.app.windows).toEqual(base.app.windows.map((window: object) => ({ ...window, visible: false })))
    // Native setup removes decorations before showing either channel.
    expect(windows.app.windows[0].decorations).toBeUndefined()
  })

  it('grants only main on Windows the three additional window operations', () => {
    const capability = read('./src-tauri/capabilities/windows-titlebar.json')
    expect(capability.platforms).toEqual(['windows'])
    expect(capability.windows).toEqual(['main'])
    expect(capability.permissions).toEqual([
      'core:window:allow-minimize',
      'core:window:allow-toggle-maximize',
      'core:window:allow-close',
    ])
  })
})
