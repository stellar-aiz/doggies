import { afterEach, expect, it, vi } from 'vitest'
import { invoke } from '@tauri-apps/api/core'
import { resolveFixtureHomeEnv } from './doggies'

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }))

afterEach(() => { vi.unstubAllEnvs(); vi.clearAllMocks() })

it('uses the native shared mapping for a fixture home', async () => {
  vi.stubEnv('VITE_DOGGIES_FIXTURE_HOME', 'fixture')
  vi.mocked(invoke).mockResolvedValue({ HOME: 'fixture', USERPROFILE: 'fixture' })
  expect(await resolveFixtureHomeEnv()).toEqual({ HOME: 'fixture', USERPROFILE: 'fixture' })
  expect(invoke).toHaveBeenCalledWith('resolve_fixture_home_env', { fixtureHome: 'fixture' })
})

it('does not inject anything when the fixture is unset', async () => {
  vi.stubEnv('VITE_DOGGIES_FIXTURE_HOME', '')
  expect(await resolveFixtureHomeEnv()).toEqual({})
  expect(invoke).not.toHaveBeenCalled()
})
