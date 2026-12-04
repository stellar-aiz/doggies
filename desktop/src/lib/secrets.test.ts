import { beforeEach, describe, expect, it, vi } from 'vitest'
import { invoke } from '@tauri-apps/api/core'
import { secretExists, saveSecret, deleteSecret, resolveSecretEnv, normalizeSecretValue } from './secrets'

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }))

beforeEach(() => vi.clearAllMocks())

describe('secrets', () => {
  it('secretExists は secret_exists command を key 付きで呼ぶ', async () => {
    vi.mocked(invoke).mockResolvedValue(true)

    const result = await secretExists('anthropic_api_key')

    expect(invoke).toHaveBeenCalledWith('secret_exists', { key: 'anthropic_api_key' })
    expect(result).toBe(true)
  })

  it('saveSecret は save_secret command を key/value 付きで呼ぶ', async () => {
    vi.mocked(invoke).mockResolvedValue(undefined)

    await saveSecret('anthropic_api_key', 'sk-ant-dummy')

    expect(invoke).toHaveBeenCalledWith('save_secret', { key: 'anthropic_api_key', value: 'sk-ant-dummy' })
  })

  it('deleteSecret は delete_secret command を key 付きで呼ぶ', async () => {
    vi.mocked(invoke).mockResolvedValue(undefined)

    await deleteSecret('anthropic_api_key')

    expect(invoke).toHaveBeenCalledWith('delete_secret', { key: 'anthropic_api_key' })
  })

  it('resolveSecretEnv はcapabilityと安全なrequest labelだけをhostへ渡す', async () => {
    vi.mocked(invoke).mockResolvedValue({ ANTHROPIC_API_KEY: 'sk-ant-dummy' })

    const result = await resolveSecretEnv(['claude'], 'shepherd lead')

    expect(invoke).toHaveBeenCalledWith('resolve_secret_env', {
      capabilities: ['claude'],
      request: 'shepherd lead',
    })
    expect(result).toEqual({ ANTHROPIC_API_KEY: 'sk-ant-dummy' })
  })

  it('capabilityなしはhost IPCを行わない', async () => {
    expect(await resolveSecretEnv([], 'project list')).toEqual({})
    expect(invoke).not.toHaveBeenCalled()
  })
})

// #2006: 2026-09-08 の実機で「110 文字・2 行・82 文字目で改行」した値が保存され、以後すべての
// Claude リクエストが `Invalid auth token` で落ちた。`value.trim()` は両端しか削らないので、
// この形は desktop の設定欄からも通っていた。
describe('normalizeSecretValue', () => {
  const wrapped = `sk-ant-oat01-${'a'.repeat(68)}\n${'b'.repeat(28)}`

  it('長命トークンは途中の改行も含めて空白をすべて除去する', () => {
    expect(wrapped).toHaveLength(110)
    expect(wrapped.split('\n')).toHaveLength(2)

    const result = normalizeSecretValue('claude_code_oauth_token', wrapped)

    expect(result).toEqual({ ok: true, value: wrapped.replace(/\s/g, '') })
  })

  it('長命トークンの prefix が違う値は保存させない', () => {
    const result = normalizeSecretValue('claude_code_oauth_token', 'sk-ant-api03-not-a-setup-token')

    expect(result.ok).toBe(false)
    if (!result.ok) expect(result.error.values).toEqual({ value0: 'sk-ant-oat01-' })
  })

  it('空欄（空白だけを含む）は保存させない', () => {
    expect(normalizeSecretValue('claude_code_oauth_token', ' \n ').ok).toBe(false)
    expect(normalizeSecretValue('anthropic_api_key', '  ').ok).toBe(false)
  })

  it('他の key は prefix を要求せず両端だけを削る（未知の形を弾いて正しい値を失わない）', () => {
    expect(normalizeSecretValue('anthropic_api_key', '  abc123  ')).toEqual({ ok: true, value: 'abc123' })
    expect(normalizeSecretValue('anthropic_api_key', ' sk-ant-api03-xyz ')).toEqual({
      ok: true,
      value: 'sk-ant-api03-xyz',
    })
  })
})
