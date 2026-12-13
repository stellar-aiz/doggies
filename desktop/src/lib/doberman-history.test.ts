import { expect, it } from 'vitest'
import { withFinishedTurns } from '@/lib/doberman'
import type { DobermanJob, DobermanTurn } from '@/lib/doberman-jobs'
import type { DobermanHistory } from '@/lib/doberman'

const turn = (turnKey: string, startedAt: number, persisted: boolean | undefined, prompt = '依頼'): DobermanTurn => ({
  turnKey, prompt, text: `回答 ${turnKey}`, startedAt, receivedAt: 0, sent: true, stopRequested: false, status: 'completed',
  result: persisted === undefined ? null : { history_persisted: persisted },
})
const job = (turns: DobermanTurn[], title: string | null = null): DobermanJob => ({
  jobId: '/p::sk1-b', projectDir: '/p', chatKey: 'sk1-b', generation: 1, revision: 1, connection: 'closed', canSend: false, ended: true, turns, title, backend: 'codex',
})
const other = { id: 'sk1-a', chat_key: 'sk1-a', at: '2026-10-24T10:00:00+09:00', author: 'me', title: 'A', turns: [] }

it('#180: 保存できたターンだけで、新しい会話の行を先頭に足し、始めた backend で再開できるようにする', () => {
  const data: DobermanHistory = { conversations: [other], invalid: [] }
  const next = withFinishedTurns(data, job([turn('tk1-1', 1000, true), turn('tk1-2', 2000, false)], '最初の依頼'))
  expect(next.conversations.map(c => c.id)).toEqual(['sk1-b', 'sk1-a'])
  const row = next.conversations[0]
  expect(row.turns.map(t => t.run_id)).toEqual(['tk1-1'])
  expect(row).toEqual(expect.objectContaining({ resumable: true, backend: 'codex', title: '最初の依頼', chat_key: 'sk1-b' }))
  expect(data.conversations).toEqual([other])
})

it('#180: 既存の行は run_id で合わせ、保存済みのターン・記録者・題名・backend を残す', () => {
  const savedTurn = { run_id: 'tk1-1', at: new Date(1000).toISOString(), author: 'me', session_id: 's', resume_session_id: null, prompt: '最初', reply: '保存済み', key_context_changed: null, memory_changed: null }
  const data: DobermanHistory = { conversations: [other, { id: 'sk1-b', chat_key: 'sk1-b', at: savedTurn.at, author: 'me', title: '保存済みの題名', backend: 'claude', resumable: true, turns: [savedTurn] }], invalid: [] }
  const next = withFinishedTurns(data, job([turn('tk1-1', 1000, true), turn('tk1-3', 3000, true)]))
  const row = next.conversations[0]
  expect(row.turns.map(t => [t.run_id, t.reply])).toEqual([['tk1-1', '保存済み'], ['tk1-3', '回答 tk1-3']])
  expect(row).toEqual(expect.objectContaining({ title: '保存済みの題名', backend: 'claude', author: 'me', at: new Date(3000).toISOString() }))
  expect(withFinishedTurns(next, job([turn('tk1-3', 3000, true)]))).toBe(next)
})

it('#180: 題名が届いていない新しい会話は、CLI の一覧と同じく「無題の会話」と出す', () => {
  const next = withFinishedTurns({ conversations: [], invalid: [] }, job([turn('tk1-1', 1000, true)]))
  expect(next.conversations[0].title).toBe('無題の会話')
})

it('#180: 保存できたターンが無ければ一覧を変えない', () => {
  const data: DobermanHistory = { conversations: [other], invalid: [] }
  expect(withFinishedTurns(data, job([turn('tk1-1', 1000, false), turn('tk1-2', 2000, undefined)]))).toBe(data)
})
