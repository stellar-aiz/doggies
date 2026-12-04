// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SecretsProvider } from './secrets-provider'
import { useSecrets } from './useSecrets'
import { secretExists } from '@/lib/secrets'

vi.mock('@/lib/secrets', () => ({
  secretExists: vi.fn(),
  saveSecret: vi.fn(),
  deleteSecret: vi.fn(),
}))

function Probe() {
  const { exists, isLoading } = useSecrets()
  return <div>{isLoading ? 'loading' : Object.values(exists).filter(Boolean).length}</div>
}

afterEach(cleanup)

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(secretExists).mockResolvedValue(true)
})

describe('SecretsProvider', () => {
  it('設定rendererのmount時だけ各keyのbooleanを一度ずつ解決する（#2181 AC-4）', async () => {
    render(
      <SecretsProvider>
        <Probe />
      </SecretsProvider>
    )

    await waitFor(() => expect(screen.getByText('3')).toBeTruthy())
    expect(vi.mocked(secretExists).mock.calls.map(([key]) => key)).toEqual([
      'anthropic_api_key',
      'claude_code_oauth_token',
      'openai_api_key',
    ])
  })
})
