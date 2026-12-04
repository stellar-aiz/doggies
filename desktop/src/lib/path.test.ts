// lib/path.ts は `@tauri-apps/api/path` の `join` へ委譲するだけの境界（#1863 AC-6）。
// 区切り文字を frontend で決め打たない（Windows で `\` になる）ことが本質なので、
// 「自前に連結していない ＝ join に渡している」ことを検査する。
import { describe, expect, it, vi } from 'vitest'

const { joinMock } = vi.hoisted(() => ({ joinMock: vi.fn() }))
vi.mock('@tauri-apps/api/path', () => ({ join: joinMock }))

import { joinPath } from './path'

describe('joinPath（#1863）', () => {
  it('パス片をそのまま @tauri-apps/api/path の join へ渡す', async () => {
    joinMock.mockResolvedValue('C:\\Users\\me\\Documents\\sample-project')

    const joined = await joinPath('C:\\Users\\me\\Documents', 'sample-project')

    expect(joinMock).toHaveBeenCalledWith('C:\\Users\\me\\Documents', 'sample-project')
    // 区切り文字は OS 側の join が決める（frontend で `/` を挟まない）。
    expect(joined).toBe('C:\\Users\\me\\Documents\\sample-project')
  })
})
