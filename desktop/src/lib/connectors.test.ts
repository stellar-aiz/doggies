import { describe, expect, it } from 'vitest'

import { canFetchConversations, parseConnectors } from './connectors'

describe('会話を取り込める connector の有無（#164）', () => {
  const connector = (fields: Record<string, unknown>) => parseConnectors([{ name: 'x', status: 'installed', ...fields }])

  it('AC-1: conversations を宣言した導入済みの connector があるときだけ true', () => {
    expect(canFetchConversations(connector({ provides: ['notify', 'conversations'] }))).toBe(true)
    expect(canFetchConversations(connector({ provides: ['notify'] }))).toBe(false)
    expect(canFetchConversations(connector({ status: 'invalid', provides: ['conversations'] }))).toBe(false)
    expect(canFetchConversations([])).toBe(false)
  })

  it('provides が無い・崩れた宣言は、能力なしとして読む', () => {
    expect(connector({})[0].provides).toEqual([])
    expect(connector({ provides: null })[0].provides).toEqual([])
    expect(connector({ provides: ['conversations', 1] })[0].provides).toEqual(['conversations'])
  })
})
