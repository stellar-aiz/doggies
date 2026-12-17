// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { DobermanChatProvider } from '@/hooks/doberman-chat-provider'
import { useDobermanChat, useDobermanTabNotice } from '@/hooks/useDobermanChat'
import { DobermanPane } from './doberman-pane'
import type { DobermanJob } from '@/lib/doberman-jobs'
import type { DobermanConversation, DobermanHistory, DobermanIndex, DobermanKeyContextSize, DobermanOverview, DobermanProposalLedger, DobermanSavedTurn } from '@/lib/doberman'
/** 整備欄の読み取り（`doberman overview`、#237）に返す中身。unreviewed は古い答えの名残で、読み取りは運ばない。 */
type PaneStatus = { unreviewed?: unknown[]; key_context?: DobermanKeyContextSize; indexes?: DobermanIndex[] }
// テストの保存済み会話は本文も持つ。一覧（list-chats）は本文を外し、本文は chat-turns で返す（#183）。
type SavedConversation = Omit<DobermanConversation, 'started_at' | 'turn_count' | 'last_run_id'> & Partial<DobermanConversation> & { turns: DobermanSavedTurn[] }
type TestHistory = Omit<DobermanHistory, 'conversations'> & { conversations: SavedConversation[] }
import type { FocusRequest } from '@/hooks/useWorkspaceFocus'
import { importedPrompt } from '@/lib/chat-attachments'
import { i18n } from '@/lib/i18n'
import { useRegisterViewedWork } from '@/hooks/useCompletionNotifications'
const mock = vi.hoisted(() => ({ jobs: [] as DobermanJob[], history: { conversations: [], invalid: [] } as TestHistory, turnsCalls: [] as string[], turnsGate: undefined as Promise<void> | undefined, turnsError: undefined as Error | undefined, turnsIncomplete: undefined as string | undefined, invoke: vi.fn(), reply: vi.fn(), del: vi.fn(), project: '/project', status: { unreviewed: [] } as PaneStatus, refreshTree: vi.fn(), patrol: null as null | { manual?: boolean; onClose: () => void }, due: false, statusCalls: 0, ledger: undefined as DobermanProposalLedger | undefined, sniffGate: undefined as Promise<void> | undefined, listCalls: 0, listGate: undefined as Promise<void> | undefined, listError: undefined as Error | undefined, listProjects: [] as string[], dueReason: undefined as string | undefined }))
const focus = vi.hoisted(() => ({ request: null as FocusRequest | null, projectPath: null as string | null, startProposal: vi.fn(), dismissProposal: vi.fn() }))
vi.mock('@/hooks/useWorkspaceFocus', () => ({ useOptionalWorkspaceFocus: () => ({ focusRequest: focus.request, projectPath: focus.projectPath }) }))
vi.mock('@/hooks/useCompletionNotifications', () => ({ useRegisterViewedWork: vi.fn() }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: (...args: unknown[]) => mock.invoke(...args) }))
const tree = vi.hoisted(() => ({ paths: [] as string[], toggle: vi.fn(), clear: vi.fn() }))
vi.mock('@/components/layout', () => ({ useActiveProject: () => ({ path: mock.project }), useSelectedPaths: () => ({ paths: tree.paths, toggle: tree.toggle, clear: tree.clear, refreshTree: mock.refreshTree }) }))
const importAttachmentMock = vi.hoisted(() => vi.fn())
vi.mock('@/lib/chat-attachments', async (importOriginal) => ({ ...await importOriginal<typeof import('@/lib/chat-attachments')>(), importAttachment: (...args: unknown[]) => importAttachmentMock(...args) }))
vi.mock('@/hooks/useListenSession', () => ({ useListenSession: () => ({ sessions: {} }) }))
vi.mock('@/hooks/useMinutesJob', () => ({ useMinutesJob: () => ({ results: {} }) }))
vi.mock('@/hooks/pane-layout-provider', () => ({ usePaneLayout: () => ({ opened: { 'session-list': true } }) }))
vi.mock('@/components/ui/pane', async (importOriginal) => ({ ...await importOriginal<typeof import('@/components/ui/pane')>(), PaneFrame: ({ children }: { children: React.ReactNode }) => <aside>{children}</aside>, PaneViewport: ({ children }: { children: React.ReactNode }) => <nav>{children}</nav>, PaneToggle: () => null }))
vi.mock('@/components/ai-agent/model-badge', () => ({ ModelBadge: () => null }))
vi.mock('@/components/ai-agent/project-file-doc', () => ({ ProjectFileDoc: ({ relPath, onSaved }: { relPath: string; onSaved?: () => void }) => <><button>{`カード ${relPath}`}</button><button onClick={onSaved}>{`保存 ${relPath}`}</button></> }))
vi.mock('@/components/ai-agent/project-memory-section', () => ({ ProjectMemorySection: () => <span>記憶</span> }))
vi.mock('@/components/markdown-preview-dialog', () => ({ MarkdownPreviewDialog: ({ relPath }: { relPath: string }) => <div role="dialog" aria-label={relPath} /> }))
vi.mock('@/components/ai-agent/agent-avatar-image', () => ({ AgentAvatarImage: () => null }))
vi.mock('@/components/ai-agent/turn-error-notice', () => ({ TurnReply: ({ text }: { text: string }) => { mock.reply(text); return <p>{text}</p> } }))
vi.mock('@/lib/doberman', () => ({
  runDobermanContextProposalStart: (...args: unknown[]) => focus.startProposal(...args),
  runDobermanDismissProposal: (...args: unknown[]) => focus.dismissProposal(...args),
  // 案件に着いたときの提案の判定は時期の答えに載る（#249）。テストは focus.startProposal で両方の判定を差し替える。
  runDobermanPatrolDue: async (...args: unknown[]) => ({ due: mock.due, reason: mock.dueReason, last: null, proposal: await focus.startProposal(...args) }),
  runDobermanOverview: async (): Promise<DobermanOverview> => {
    mock.statusCalls++
    const gate = mock.sniffGate
    mock.sniffGate = undefined
    const ledger = structuredClone(mock.ledger)
    const status = structuredClone(mock.status)
    if (gate) await gate
    return { indexes: status.indexes ?? [], targets: {}, key_context: status.key_context as DobermanKeyContextSize, waiting: ledger?.waiting ?? null }
  },
  runDobermanListChats: async ({ projectDir }: { projectDir: string }) => {
    mock.listCalls++
    mock.listProjects.push(projectDir)
    const snapshot = structuredClone(mock.history)
    const gate = mock.listGate
    const error = mock.listError
    mock.listGate = undefined
    mock.listError = undefined
    if (gate) await gate
    if (error) throw error
    return { ...snapshot, conversations: snapshot.conversations.map(({ turns, ...c }) => ({
      // 年月の分類を問わないテストは当月に置く（分類を見るテストは started_at を明示する）。
      started_at: new Date().toISOString(), turn_count: turns.length, last_run_id: turns.at(-1)?.run_id ?? '', ...c,
    })) }
  },
  runDobermanChatTurns: async ({ chatKey }: { chatKey: string }) => {
    mock.turnsCalls.push(chatKey)
    const turns = structuredClone(mock.history.conversations.find(c => c.id === chatKey)?.turns ?? [])
    const gate = mock.turnsGate
    const error = mock.turnsError
    // turnsIncomplete は、その会話の最新ターンを読めなかった（または所属が合わず外した）とみなす会話の鍵。
    const incomplete = mock.turnsIncomplete === chatKey
    mock.turnsGate = undefined
    mock.turnsError = undefined
    mock.turnsIncomplete = undefined
    if (gate) await gate
    if (error) throw error
    return incomplete ? { turns: turns.slice(0, -1), complete: false } : { turns, complete: true }
  },
  deleteDobermanChat: (...args: unknown[]) => mock.del(...args),
  runDobermanGroomPlan: async () => ({ candidates: [], excluded: [], total_bytes: 0, plan_path: '', notice: '' }),
  runDobermanGroomApply: async () => ({ deleted: [], kept: [], failed: [], freed_bytes: 0 }),
  // 一括整備（自動・手動）。手動の入口は「今すぐ整備する」だけ（#236）。
  runDobermanAutoPatrol: (options: { manual?: boolean; onClose: () => void }) => { mock.patrol = options; return { cancel: () => {} } },
  runDobermanPatrolStopped: async () => true,
}))
vi.mock('@/lib/project-settings', () => ({ getProjectSetting: async () => null }))
const makeJob = (key = 'sk1-' + 'a'.repeat(32)): DobermanJob => ({
  jobId: `/project::${key}`, projectDir: '/project', chatKey: key, generation: 1, revision: 1,
  connection: 'ready', canSend: true, ended: false, turns: [], title: '会話A',
})
const savedTurn = (run_id: string, prompt: string, reply: string, proposal_revision?: string): DobermanSavedTurn => ({
  run_id, at: '2026-12-13T00:00:00Z', author: null, session_id: null, resume_session_id: null, prompt, reply, key_context_changed: false, memory_changed: false, ...(proposal_revision && { proposal_revision }),
})
const saved = (id: string, title: string): SavedConversation => ({ id, chat_key: id, at: '2026-10-24', author: null, title, turns: [] })
beforeEach(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn()
  mock.reply.mockClear()
  mock.refreshTree.mockClear(); mock.patrol = null; mock.due = false
  tree.paths = []; tree.toggle.mockReset(); tree.clear.mockReset(); importAttachmentMock.mockReset()
  mock.del.mockReset().mockImplementation(async ({ chatKey }: { chatKey: string }) => {
    mock.history.conversations = mock.history.conversations.filter(c => c.id !== chatKey)
  })
  mock.ledger = undefined; mock.sniffGate = undefined; mock.statusCalls = 0; mock.listCalls = 0; mock.listGate = undefined; mock.listError = undefined; mock.listProjects = []; mock.dueReason = undefined; mock.turnsCalls = []; mock.turnsGate = undefined; mock.turnsError = undefined; mock.turnsIncomplete = undefined
  mock.jobs = []; mock.history = { conversations: [], invalid: [] }; mock.project = '/project'; mock.status = { unreviewed: [] }; focus.request = null
  // 案件に着いたときの判定（checkArrival）が件数を取る。タブの表示では数え直さない（#221）ので、既定で案件に着いておく。
  focus.projectPath = '/project'; focus.startProposal.mockReset().mockResolvedValue({ status: 'no_proposal' })
  mock.invoke.mockReset().mockImplementation(async (command: string, args?: { request: { chatKey: string; turnKey: string; text: string } }) => {
    if (command === 'list_doberman_jobs') return structuredClone(mock.jobs)
    if (command === 'start_doberman_chat') { const job = makeJob(args!.request.chatKey); mock.jobs.push(job); return structuredClone(job) }
    if (command === 'send_doberman_prompt') {
      const job = mock.jobs[0]; job.revision++
      job.turns.push({ turnKey: args!.request.turnKey, prompt: args!.request.text, text: '', status: 'submitted', startedAt: 1, receivedAt: 0, sent: false, stopRequested: false })
      return structuredClone(job)
    }
  })
})
afterEach(cleanup)
const mount = () => render(<DobermanChatProvider><DobermanPane /></DobermanChatProvider>)
const send = async () => {
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '依頼' } })
  fireEvent.click(screen.getByRole('button', { name: '送信' }))
  await waitFor(() => expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(''))
  await screen.findByRole('button', { name: '生成を停止' })
}
it('起動前の予告は見出し 1 行に畳み、押すと影響と対処の全文を開く（#3107）', async () => {
  const job = makeJob('a')
  job.warnings = [{ key: 'claude_code_oauth_token', title: '長命トークンが未設定です', impact: '回転する資格情報で走ります。', remedy: '設定に貼り付けてください。' }]
  mock.jobs = [job]
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  const details = (await screen.findByText('長命トークンが未設定です')).closest('details') as HTMLDetailsElement
  expect(details.open).toBe(false)
  expect(document.querySelectorAll('p.text-amber-700')).toHaveLength(0)
  // 会話の先頭に置く。スクロールする領域の中で、会話と一緒に流れる（#3124）。
  expect(details.closest('[data-scroll-viewport]')?.firstElementChild?.firstElementChild?.contains(details)).toBe(true)
  fireEvent.click(details.querySelector('summary')!)
  expect(details.open).toBe(true)
  expect(details.querySelector('p')?.textContent).toBe('回転する資格情報で走ります。 設定に貼り付けてください。')
  fireEvent.click(details.querySelector('summary')!)
  expect(details.open).toBe(false)
})
it('opens the requested conversation once and rejects unrelated or missing targets', async () => {
  const a = makeJob('a'); a.title = '会話A'; a.turns = [{ turnKey: 't', prompt: '質問A', text: '回答A', status: 'streaming', startedAt: 1, receivedAt: 0, sent: true, stopRequested: false }]
  const b = makeJob('b'); b.title = '会話B'; b.turns = [{ ...a.turns[0], turnKey: 'u', prompt: '質問B', text: '回答B' }]
  mock.jobs = [a, b]
  const view = mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話B' }))
  expect(await screen.findByText('回答B')).toBeTruthy()
  focus.request = { projectPath: '/project', agent: 'plan', target: { kind: 'thread', chatId: 'a' }, nonce: 1 }
  view.rerender(<DobermanChatProvider><DobermanPane /></DobermanChatProvider>)
  expect(await screen.findByText('回答A')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '会話B' }))
  expect(await screen.findByText('回答B')).toBeTruthy()
  for (const request of [
    { projectPath: '/other', agent: 'plan', target: { kind: 'thread', chatId: 'a' }, nonce: 2 },
    { projectPath: '/project', agent: 'work', target: { kind: 'thread', chatId: 'a' }, nonce: 3 },
    { projectPath: '/project', agent: 'plan', target: { kind: 'thread', chatId: 'missing' }, nonce: 4 },
  ] as FocusRequest[]) {
    focus.request = request
    view.rerender(<DobermanChatProvider><DobermanPane /></DobermanChatProvider>)
    expect(screen.getByText('回答B')).toBeTruthy()
  }
})
it('opens the requested conversation when entering a project for the first time', async () => {
  const a = makeJob('a')
  a.turns = [{ turnKey: 't', prompt: '質問A', text: '回答A', status: 'streaming', startedAt: 1, receivedAt: 0, sent: true, stopRequested: false }]
  mock.jobs = [a]; mock.project = '/other'
  const view = mount()
  await waitFor(() => expect(mock.invoke).toHaveBeenCalledWith('list_doberman_jobs', expect.anything()))
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 150)) })
  mock.project = '/project'
  focus.request = { projectPath: '/project', agent: 'plan', target: { kind: 'thread', chatId: 'a' }, nonce: 1 }
  view.rerender(<DobermanChatProvider><DobermanPane /></DobermanChatProvider>)
  expect(await screen.findByText('回答A')).toBeTruthy()
})
// 整備の作業行はホームを行き先に持つ（#3435）。
const homeRequest = (nonce: number, over: Partial<FocusRequest> = {}): FocusRequest => ({ projectPath: '/project', agent: 'plan', target: { kind: 'home' }, nonce, ...over })
const rerenderPane = (view: ReturnType<typeof mount>) => view.rerender(<DobermanChatProvider><DobermanPane /></DobermanChatProvider>)
const lastViewed = () => vi.mocked(useRegisterViewedWork).mock.calls.at(-1)![0]
it('#3435: a home request leaves the conversation running and is applied only once (AC-1, AC-5, AC-8)', async () => {
  withTurns()
  const view = mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  expect(await screen.findByText('回答A')).toBeTruthy()
  expect(lastViewed()).toMatchObject({ target: { kind: 'thread', chatId: 'a' } })
  focus.request = homeRequest(1)
  rerenderPane(view)
  expect(await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '戻る' })).toBeNull()
  expect(lastViewed()).toMatchObject({ projectPath: '/project', agent: 'plan', target: { kind: 'home' } })
  expect(mock.invoke.mock.calls.some(([command]) => command === 'stop_doberman_turn' || command === 'close_doberman_chat')).toBe(false)
  // Choosing the conversation afterwards is not pulled back home by the same request.
  fireEvent.click(screen.getByRole('button', { name: '会話A' }))
  expect(await screen.findByText('回答A')).toBeTruthy()
  rerenderPane(view)
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 150)) })
  expect(screen.getByRole('button', { name: '戻る' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeNull()
})
it('#3435: a home request on the home screen keeps the screen and the typed draft (AC-6)', async () => {
  const view = mount()
  await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '書きかけ' } })
  focus.request = homeRequest(1)
  rerenderPane(view)
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('書きかけ')
  expect(screen.getByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
})
it('#3435: home requests for another dog or project are not applied (AC-8)', async () => {
  withTurns()
  const view = mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  expect(await screen.findByText('回答A')).toBeTruthy()
  for (const request of [homeRequest(1, { projectPath: '/other' }), homeRequest(2, { agent: 'work' })]) {
    focus.request = request
    rerenderPane(view)
    expect(screen.getByText('回答A')).toBeTruthy()
    expect(screen.getByRole('button', { name: '戻る' })).toBeTruthy()
  }
})
it('#3435: entering a project from another one opens home even when a saved conversation was selected there (AC-2)', async () => {
  mock.history.conversations.push({
    id: 'sk1-saved', chat_key: 'sk1-saved', at: '2026-10-24', author: null, title: '保存済みの会話',
    turns: [{ run_id: 'r', at: '2026-10-24', author: null, session_id: null, resume_session_id: null, prompt: '前の依頼', reply: '前の回答', key_context_changed: false, memory_changed: false }],
  })
  const view = mount()
  fireEvent.click(await screen.findByRole('button', { name: '保存済みの会話' }))
  expect(await screen.findByText('前の回答')).toBeTruthy()
  mock.project = '/other'
  rerenderPane(view)
  expect(await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
  // Coming back re-reads the history; the request must not wait for it or be undone by it.
  mock.project = '/project'
  focus.request = homeRequest(1)
  rerenderPane(view)
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 150)) })
  expect(screen.getByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
  expect(screen.queryByText('前の回答')).toBeNull()
  expect(screen.queryByRole('button', { name: '戻る' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '保存済みの会話' }))
  expect(await screen.findByText('前の回答')).toBeTruthy()
})
it('shows checking, the first-open guidance, and then no proposal on reopening', async () => {
  let finish: (value: { status: 'baseline' }) => void = () => {}
  focus.projectPath = '/project'
  focus.startProposal.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValue({ status: 'no_proposal' })
  const view = mount()
  // 判定は時期の問い合わせの中で走る（#249）。答えが届くまで確認中とは出さない（判定を省く到達もあるため）
  await waitFor(() => expect(focus.startProposal).toHaveBeenCalledTimes(1))
  expect(screen.queryByText('議事録を確認中…')).toBeNull()
  expect(screen.queryByRole('button', { name: '提案を見る' })).toBeNull()
  await act(async () => finish({ status: 'baseline' }))
  expect(await screen.findByText('次回から、追加・変更された議事録を確認します')).toBeTruthy()
  focus.projectPath = null
  rerenderPane(view)
  focus.projectPath = '/project'
  rerenderPane(view)
  expect(await screen.findByText('更新提案はありません')).toBeTruthy()
  expect(screen.queryByText('次回から、追加・変更された議事録を確認します')).toBeNull()
})

it.each(['no_change', 'failed'] as const)('shows the outcome of an automatic check: %s', async outcome => {
  focus.projectPath = '/project'
  focus.startProposal.mockResolvedValue({ status: 'checking', chat_key: 'automatic', title: 'キーコンテクストの更新案' })
  mount()
  await waitFor(() => expect(mock.jobs[0]?.turns[0]?.status).toBe('submitted'))
  expect(await screen.findByText('議事録を確認中…')).toBeTruthy()
  const job = mock.jobs[0]
  job.turns[0] = { ...job.turns[0], status: 'completed', result: { proposal_outcome: outcome } }
  job.revision++
  expect(await screen.findByText(outcome === 'no_change' ? '更新提案はありません' : '議事録を確認できませんでした。「提案を確認する」で、もう一度確認できます。')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '提案を見る' })).toBeNull()
  if (outcome === 'no_change') expect(screen.queryByRole('button', { name: '会話A' })).toBeNull()
})

it('opens the saved key-context proposal from maintenance without sending a prompt', async () => {
  mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply' }] }
  mock.history.conversations.push({
    id: 'sk1-proposal', chat_key: 'sk1-proposal', at: '2026-10-24', author: null, title: '更新案',
    turns: [{ run_id: 'r', at: '2026-10-24', author: null, session_id: null, resume_session_id: null, prompt: '議事録を確認', reply: '提案の内容', key_context_changed: false, memory_changed: false }],
  })
  mount()
  expect(await screen.findByRole('button', { name: '更新案 返事待ち' })).toBeTruthy()
  fireEvent.click(await screen.findByRole('button', { name: '提案を見る' }))
  expect(await screen.findByText('提案の内容')).toBeTruthy()
  expect(sentTexts()).toHaveLength(0)
  expect(screen.queryByRole('button', { name: /議事録から更新案を再検討/ })).toBeNull()
})
it('dismisses the waiting proposal from the maintenance card without opening the conversation (Issue #120)', async () => {
  mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply', revision: 'tk1-shown' }] }
  focus.dismissProposal.mockReset().mockImplementation(async ({ chatKey }: { chatKey: string }) => {
    mock.ledger = { waiting: [] }
    return { outcome: 'dismissed', chat_key: chatKey, message: '更新案を見送りました。' }
  })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '提案を見送る' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '提案を見送る' })).toBeNull())
  expect(screen.queryByRole('button', { name: '提案を見る' })).toBeNull()
  expect(focus.dismissProposal).toHaveBeenCalledWith(expect.objectContaining({ projectDir: '/project', chatKey: 'sk1-proposal', revision: 'tk1-shown' }))
  expect(sentTexts()).toHaveLength(0)
  expect(mock.invoke).not.toHaveBeenCalledWith('start_doberman_chat', expect.anything())
})
it('refreshes to the latest proposal and asks to review it again when the shown revision is stale (Issue #120)', async () => {
  mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply', revision: 'tk1-old' }] }
  focus.dismissProposal.mockReset().mockImplementation(async ({ chatKey }: { chatKey: string }) => {
    mock.ledger = { waiting: [{ kind: 'proposal', chat_key: chatKey, consent: 'apply', revision: 'tk1-new' }] }
    return { outcome: 'revision_mismatch', chat_key: chatKey, message: '' }
  })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '提案を見送る' }))
  expect(await screen.findByText('提案の内容が変わりました。最新の提案を確認してください。')).toBeTruthy()
  fireEvent.click(await screen.findByRole('button', { name: '提案を見送る' }))
  await waitFor(() => expect(focus.dismissProposal).toHaveBeenCalledTimes(2))
  expect(focus.dismissProposal).toHaveBeenLastCalledWith(expect.objectContaining({ revision: 'tk1-new' }))
})
it('keeps the proposal row, conversation badge and reply revision consistent across delayed ledger reads', async () => {
  function RefreshStatus() {
    const { refreshOverview } = useDobermanChat()
    return <button onClick={() => refreshOverview('/project')}>状態を読取</button>
  }
  let releaseBeforePublish = () => {}
  mock.sniffGate = new Promise<void>(resolve => { releaseBeforePublish = resolve })
  mock.ledger = { waiting: [] }
  focus.projectPath = '/project'
  focus.startProposal.mockResolvedValue({ status: 'checking', chat_key: 'automatic', title: 'キーコンテクストの更新案' })
  render(<DobermanChatProvider><RefreshStatus /><DobermanPane /></DobermanChatProvider>)
  await waitFor(() => expect(mock.jobs[0]?.turns[0]?.status).toBe('submitted'))
  const job = mock.jobs[0]
  const published = job.turns[0]
  mock.ledger = { waiting: [{ kind: 'proposal', chat_key: job.chatKey, consent: 'apply' }] }
  job.turns[0] = { ...published, text: '提案の内容', status: 'completed', result: {
    history_persisted: true, proposal_outcome: 'published', proposal_revision: published.turnKey,
  } }
  job.revision++
  const openProposal = await screen.findByRole('button', { name: '提案を見る' })
  await act(async () => releaseBeforePublish())
  expect(screen.getByRole('button', { name: '会話A 返事待ち' })).toBeTruthy()
  fireEvent.click(openProposal)
  expect(await screen.findByText('提案の内容')).toBeTruthy()

  let releaseBeforeAnswer = () => {}
  mock.sniffGate = new Promise<void>(resolve => { releaseBeforeAnswer = resolve })
  fireEvent.click(screen.getByRole('button', { name: '状態を読取' }))
  const invoke = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation(async (command, args) => {
    const snapshot = await invoke(command, args)
    if (command !== 'send_doberman_prompt' || args.request.text !== '見送る') return snapshot
    // A local reply can finish before the renderer receives a running snapshot.
    mock.ledger = { waiting: [] }
    job.turns[1] = { ...job.turns[1], text: '更新案を見送りました。', status: 'completed', result: { history_persisted: true } }
    job.revision++
    return structuredClone(job)
  })
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '見送る' } })
  fireEvent.click(screen.getByRole('button', { name: '送信' }))
  await waitFor(() => expect(sentTexts()).toContain('見送る'))
  expect(mock.invoke.mock.calls.find(([command, args]) => command === 'send_doberman_prompt' && args.request.text === '見送る')?.[1].request)
    .toMatchObject({ proposalRevision: published.turnKey })

  expect(await screen.findByText('更新案を見送りました。')).toBeTruthy()
  // 見送りの後の取り直しは、動いている読み取り（見送りの前の台帳）が終わってから 1 回走る（#209）。古い台帳は採らない。
  await act(async () => releaseBeforeAnswer())
  await screen.findByRole('button', { name: /^会話A$/ })
  expect(screen.queryByRole('button', { name: '会話A 返事待ち' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '戻る' }))
  expect(await screen.findByText('更新提案はありません')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '提案を見る' })).toBeNull()
})

it('renders partial text once, keeps stop pending until terminal, and marks unsaved replies', async () => {
  mount(); await send()
  mock.jobs[0].turns[0].text = '途中の回答'; mock.jobs[0].turns[0].status = 'streaming'; mock.jobs[0].revision++
  expect(await screen.findByText('途中の回答')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '生成を停止' }))
  expect(screen.getByRole('button', { name: '生成を停止' })).toBeTruthy()
  mock.jobs[0].turns[0].status = 'stopped'; mock.jobs[0].turns[0].result = { history_persisted: false }; mock.jobs[0].revision++
  expect(await screen.findByText('停止しました。途中の回答を保持しています。')).toBeTruthy()
  expect(screen.getAllByText('途中の回答')).toHaveLength(1)
  expect(screen.getByText('この回答の履歴を保存できませんでした。')).toBeTruthy()
})
it('Escape stops only the visible conversation once', async () => {
  const view = mount(); await send()
  await act(async () => {
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' })
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' })
    await Promise.resolve()
  })
  expect(mock.invoke.mock.calls.filter(([command]) => command === 'stop_doberman_turn')).toHaveLength(1)
  view.rerender(<DobermanChatProvider><DobermanPane avatarActive={false} /></DobermanChatProvider>)
  fireEvent.keyDown(window, { key: 'Escape' })
  expect(mock.invoke.mock.calls.filter(([command]) => command === 'stop_doberman_turn')).toHaveLength(1)
})
it('reattaches after renderer remount and never sends the prompt again', async () => {
  const view = mount(); await send(); view.unmount()
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  expect(await screen.findByRole('button', { name: '生成を停止' })).toBeTruthy()
  expect(mock.invoke.mock.calls.filter(c => c[0] === 'send_doberman_prompt')).toHaveLength(1)
})
it('returns not_sent to the draft and discards stale revisions', async () => {
  mount(); await send()
  mock.jobs[0].turns[0].status = 'not_sent'; mock.jobs[0].revision++
  await waitFor(() => expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('依頼'))
  mock.jobs[0].revision--; mock.jobs[0].turns[0].status = 'streaming'
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 160)) })
  expect(screen.queryByRole('button', { name: '生成を停止' })).toBeNull()
})
const BUSY_NOTE = '提案を作成・修正中のため返信を開始できませんでした。終了後に最新案と入力を確認して再送してください。'
const busy = (turn: DobermanJob['turns'][number]) => { turn.status = 'not_sent'; turn.result = { proposal_outcome: 'busy', history_persisted: false } }
it('#259 AC-2: 送信の応答より先に busy が届いても、理由を示し、送信文を入力欄に一度だけ戻し、自動では送らない', async () => {
  const original = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation(async (command: string, args?: { request: { chatKey: string; turnKey: string; text: string } }) => {
    const result = await original(command, args)
    if (command === 'send_doberman_prompt' && sends().length === 1) {
      // CLI は提案のロックを取れずにすぐ未送信で返す。poll がこれを先に取り込む
      busy(mock.jobs[0].turns.at(-1)!); mock.jobs[0].revision++
      await new Promise(resolve => setTimeout(resolve, 250))
    }
    return result
  })
  mount()
  typeDraft('反映して')
  fireEvent.click(sendButton())
  expect(await screen.findByText(BUSY_NOTE)).toBeTruthy()
  await waitFor(() => expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('反映して'))
  mock.jobs[0].revision++ // 結果を取り直しても重ねて戻さない
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 300)) })
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('反映して')
  expect(sends()).toHaveLength(1)
  fireEvent.click(sendButton())
  await waitFor(() => expect(sends()).toHaveLength(2))
  expect(sends()[1][1]).toMatchObject({ request: { text: '反映して' } })
  await waitFor(() => expect(screen.queryByText(BUSY_NOTE)).toBeNull())
})
// 提案のロックの取り合い（#260 AC-2）。該当する提案の会話だけを、理由を示して止める。
const PENDING = { kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply', revision: 'tk1-shown' } as const
const savedProposal = () => ({ ...saved('sk1-proposal', '更新案'), turns: [savedTurn('r', '議事録を確認', '提案の内容', 'tk1-shown')] })
it('#260 AC-2: 見送りの処理中は、その案の会話だけ送信を止めて理由を出す。下書き・閲覧・通常の会話は使え、解除後も自動では送らない', async () => {
  let finish = () => {}
  mock.ledger = { waiting: [PENDING] }
  mock.history.conversations = [savedProposal()]
  focus.dismissProposal.mockReset().mockImplementation(() => new Promise(resolve => { finish = () => resolve({ outcome: 'busy', chat_key: 'sk1-proposal', message: '' }) }))
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '提案を見送る' }))
  expect((screen.getByRole('button', { name: '見送り中…' }) as HTMLButtonElement).disabled).toBe(true)
  // 通常の会話（ホームの新しい会話）は止めない
  typeDraft('質問')
  expect((sendButton() as HTMLButtonElement).disabled).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '提案を見る' }))
  expect(await screen.findByText('提案の内容')).toBeTruthy()
  typeDraft('反映して')
  expect(screen.getByText('提案を見送り中です。終わってから送信してください。入力は残ります。')).toBeTruthy()
  expect((sendButton() as HTMLButtonElement).disabled).toBe(true)
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  await act(async () => finish())
  await waitFor(() => expect((sendButton() as HTMLButtonElement).disabled).toBe(false))
  expect(screen.queryByText(/提案を見送り中です/)).toBeNull()
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('反映して')
  expect(sends()).toHaveLength(0)
})
it('#260 AC-2: 返信の処理中はカードの見送りを理由付きで止める。整備の本体だけの実行中は返信できる', async () => {
  focus.startProposal.mockResolvedValue({ status: 'waiting', waiting: [PENDING] })
  mock.ledger = { waiting: [PENDING] }
  mock.history.conversations = [savedProposal()]
  const job = makeJob('sk1-proposal')
  job.turns = [{ turnKey: 'tk1-fix', prompt: '直して', text: '', status: 'streaming', startedAt: 1, receivedAt: 0, sent: true, stopRequested: false }]
  mock.jobs = [job]
  mount()
  expect(await screen.findByText('ドーベルマンが提案を作成・修正中です。終わってからもう一度お試しください。')).toBeTruthy()
  expect((screen.getByRole('button', { name: '提案を見送る' }) as HTMLButtonElement).disabled).toBe(true)
  job.turns[0] = { ...job.turns[0], status: 'completed', result: { history_persisted: true } }; job.revision++
  await waitFor(() => expect((screen.getByRole('button', { name: '提案を見送る' }) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button', { name: '今すぐ整備する' }))
  await waitFor(() => expect(screen.getByText('整備中')).toBeTruthy())
  fireEvent.click(screen.getByRole('button', { name: '提案を見る' }))
  await screen.findByText('直して')
  typeDraft('反映して')
  await waitFor(() => expect((sendButton() as HTMLButtonElement).disabled).toBe(false))
})
it('#260 AC-6: 回答の後の確認が遅れている間は提案欄だけで案内し、案なしとも整備中とも言わない', async () => {
  let answer: (value: unknown) => void = () => {}
  focus.startProposal
    .mockResolvedValueOnce({ status: 'no_proposal', waiting: [PENDING] })
    .mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
  focus.dismissProposal.mockReset().mockImplementation(async () => {
    mock.ledger = { waiting: [] }
    return { outcome: 'dismissed', chat_key: 'sk1-proposal', message: '' }
  })
  mock.ledger = { waiting: [PENDING] }
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '提案を見送る' }))
  expect(await screen.findByText('議事録を確認中…')).toBeTruthy()
  for (const text of ['更新提案はありません', '整備中', '整備済み', '確認待ち']) expect(screen.queryByText(text)).toBeNull()
  await act(async () => answer({ status: 'no_proposal', waiting: [] }))
  expect(await screen.findByText('更新提案はありません')).toBeTruthy()
  expect(screen.queryByText('議事録を確認中…')).toBeNull()
})
it('#259 AC-7: 結果待ちの間に入力した文と、添付参照込みの送信文が一度ずつ残る', async () => {
  const sentText = importedPrompt('資料を見て', [], [{ relPath: '2_Data/notes.md' } as never])
  mount()
  typeDraft(sentText)
  fireEvent.click(sendButton())
  await waitFor(() => expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(''))
  typeDraft('追記')
  busy(mock.jobs[0].turns.at(-1)!); mock.jobs[0].revision++
  await waitFor(() => expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(`追記\n${sentText}`))
  mock.jobs[0].revision++
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 300)) })
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(`追記\n${sentText}`)
  expect(screen.getByText(BUSY_NOTE)).toBeTruthy()
  expect(sends()).toHaveLength(1)
})
it('offers another conversation while one is running and keeps the stop target distinct', async () => {
  mount(); await send()
  fireEvent.click(screen.getByRole('button', { name: '新しい会話' }))
  expect(screen.queryByRole('button', { name: '生成を停止' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '会話A' }))
  fireEvent.click(screen.getByRole('button', { name: '生成を停止' }))
  expect(mock.invoke).toHaveBeenCalledWith('stop_doberman_turn', expect.objectContaining({ jobId: mock.jobs[0].jobId }))
})
const starts = () => mock.invoke.mock.calls.filter(c => c[0] === 'start_doberman_chat')
const sends = () => mock.invoke.mock.calls.filter(c => c[0] === 'send_doberman_prompt')
const typeDraft = (text: string) => fireEvent.change(screen.getByRole('textbox'), { target: { value: text } })
const sendButton = () => screen.getByRole('button', { name: '送信' }) as HTMLButtonElement
/** 会話の起動（再開を含む）を止めておき、返した関数で完了させる。 */
const gateStart = () => {
  let release!: () => void
  const original = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation(async (command: string, args?: { request: { chatKey: string } }) => {
    if (command === 'start_doberman_chat') await new Promise<void>(resolve => { release = resolve })
    return original(command, args)
  })
  return () => release()
}
it('#188 AC-3: 一覧で再開できない会話は、本文を読め、理由を示し、送信ボタンでも Enter でも AI を起動しない', async () => {
  mock.history.conversations.push({
    id: 'sk1-old', chat_key: 'sk1-old', resumable: false, resume_reason: 'chat_record_missing', at: '2026-10-24', author: null, title: '記録の欠けた会話',
    turns: [{ run_id: 'tk1-old', at: '2026-10-24T10:00:00+09:00', author: null, session_id: null, resume_session_id: null, prompt: '以前の依頼', reply: '以前の回答', key_context_changed: null, memory_changed: null }],
  })
  mount(); fireEvent.click(await screen.findByRole('button', { name: '記録の欠けた会話' }))
  expect(await screen.findByText('以前の回答')).toBeTruthy()
  expect(screen.getByText('以前の依頼')).toBeTruthy()
  expect(screen.getByText('この会話を再開できません: chat_record_missing', { exact: false })).toBeTruthy()
  typeDraft('続きの依頼')
  expect(sendButton().disabled).toBe(true)
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  expect(starts()).toHaveLength(0)
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('続きの依頼')
})
it('#188 AC-1: 終了済みの会話は、選んで入力欄に下書きを書くだけでは AI を起動せず、手動の再開ボタンも無い', async () => {
  mock.history.conversations.push({ ...saved('sk1-ok', '続ける会話'), resumable: true, backend: 'codex' })
  mount(); fireEvent.click(await screen.findByRole('button', { name: '続ける会話' }))
  await waitFor(() => expect(mock.turnsCalls).toEqual(['sk1-ok']))
  fireEvent.focus(screen.getByRole('textbox'))
  typeDraft('下書き')
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  expect(screen.queryByRole('button', { name: 'この会話を再開' })).toBeNull()
  expect(starts()).toHaveLength(0)
})
it('#188 AC-3: 一覧の後で再開情報が欠けたら、送信は理由を示して下書きを残し、新しい会話へは送らない', async () => {
  mock.history.conversations.push({ ...saved('sk1-gone', '消えた記録'), resumable: true, backend: 'claude' })
  const original = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation(async (command: string, args?: { request: { requireExisting?: boolean } }) => {
    if (command === 'start_doberman_chat' && args?.request.requireExisting) throw new Error('chat_record_missing')
    return original(command, args)
  })
  mount(); fireEvent.click(await screen.findByRole('button', { name: '消えた記録' }))
  typeDraft('続きの依頼')
  // 本文が揃うまで送らない（#183）。
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  fireEvent.click(sendButton())
  expect(await screen.findByText('Error: chat_record_missing')).toBeTruthy()
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('続きの依頼')
  expect(starts()).toHaveLength(1)
  expect(starts()[0][1]).toEqual(expect.objectContaining({ request: expect.objectContaining({ requireExisting: true, chatKey: 'sk1-gone' }) }))
  expect(sends()).toHaveLength(0)
})
it('#188・#189: 今回始めて閉じた会話は、一覧に載って本文が揃うまで送信でも再開せず、揃ったら保存済みの backend で一度だけ送る', async () => {
  const b = { ...makeJob('sk1-new'), title: '新しく始めた会話', connection: 'closed' as const, canSend: false, ended: true, backend: 'codex' as const }
  b.turns = [{ turnKey: 'tk1-new', prompt: '依頼N', text: '回答N', status: 'completed', startedAt: 1000, receivedAt: 0, sent: true, stopRequested: true, result: { history_persisted: true } }]
  mock.jobs = [b]
  const user = userEvent.setup()
  mount()
  await user.click(await screen.findByRole('button', { name: '新しく始めた会話' }))
  // 手元の本文は見えるが、取り直した一覧に無いので、送信ボタンでも Enter でも再開しない。
  expect(await screen.findByText('回答N')).toBeTruthy()
  const notice = await screen.findByText(/保存済みの会話の一覧にこの会話が見つかりません/)
  expect(mock.listCalls).toBe(2)
  typeDraft('続きN')
  expect(sendButton().disabled).toBe(true)
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  expect(starts()).toHaveLength(0)
  expect(screen.queryByRole('button', { name: 'この会話を再開' })).toBeNull()
  // 一覧に載ったら本文を読み、揃ってから保存済みの backend で再開して一度だけ送る。
  mock.history.conversations.push({ ...saved('sk1-new', '新しく始めた会話'), backend: 'codex', resumable: true, turns: [savedTurn('tk1-new', '依頼N', '回答N')] })
  expect(notice).toBeTruthy()
  await user.click(screen.getByRole('button', { name: '再試行' }))
  await waitFor(() => expect(mock.turnsCalls).toContain('sk1-new'))
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  expect(screen.getAllByText('回答N')).toHaveLength(1)
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('続きN')
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  // 送信中は送信ボタンが停止に替わり、Enter の連打も二重に送らない。
  expect(screen.queryByRole('button', { name: '送信' })).toBeNull()
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  await waitFor(() => expect(sentTexts()).toEqual(['続きN']))
  expect(starts()).toHaveLength(1)
  expect(starts()[0][1]).toEqual(expect.objectContaining({ request: expect.objectContaining({ chatKey: 'sk1-new', requireExisting: true, backend: 'codex' }) }))
  expect(mock.listCalls).toBe(3)
})
it('#189 AC-6・#188: 一覧の取り直しに失敗したら、送信でも再開せず下書きを残し、再試行で本文が揃ってから送れる', async () => {
  const b = { ...makeJob('sk1-new'), title: '新しく始めた会話', connection: 'closed' as const, canSend: false, ended: true, backend: 'codex' as const }
  b.turns = [{ turnKey: 'tk1-new', prompt: '依頼N', text: '回答N', status: 'completed', startedAt: 1000, receivedAt: 0, sent: true, stopRequested: false, result: { history_persisted: true } }]
  mock.jobs = [b]
  const user = userEvent.setup()
  mount()
  await screen.findByRole('button', { name: '新しく始めた会話' })
  await waitFor(() => expect(mock.listCalls).toBe(1))
  mock.listError = new Error('list failed')
  await user.click(screen.getByRole('button', { name: '新しく始めた会話' }))
  const alert = (await screen.findByText(/list failed/)).closest('[role="alert"]') as HTMLElement
  typeDraft('続きN')
  expect(sendButton().disabled).toBe(true)
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  expect(starts()).toHaveLength(0)
  mock.history.conversations.push({ ...saved('sk1-new', '新しく始めた会話'), backend: 'codex', resumable: true, turns: [savedTurn('tk1-new', '依頼N', '回答N')] })
  await user.click(within(alert).getByRole('button', { name: '再試行' }))
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  expect(starts()).toHaveLength(0)
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('続きN')
})
it('#189 AC-6・#188: 初回の一覧取得が終わる前・失敗した後も、保存したことのある終了済みの会話は本文が揃うまで送信でも再開しない', async () => {
  const b = { ...makeJob('sk1-new'), title: '保存済みの会話', connection: 'closed' as const, canSend: false, ended: true, backend: 'codex' as const }
  b.turns = [{ turnKey: 'tk1-new', prompt: '依頼N', text: '回答N', status: 'completed', startedAt: 1000, receivedAt: 0, sent: true, stopRequested: false, result: { history_persisted: true } }]
  mock.jobs = [b]
  mock.listError = new Error('list failed')
  const releaseList = holdList()
  const user = userEvent.setup()
  mount()
  // 初回の取得を保留している間に選ぶ。手元の本文は見えるが、送信ボタンでも Enter でも再開しない。
  await user.click(await screen.findByRole('button', { name: '保存済みの会話' }))
  expect(await screen.findByText('回答N')).toBeTruthy()
  typeDraft('続きN')
  await pasteImage()
  expect(sendButton().disabled).toBe(true)
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  // 初回の取得が失敗しても止めたまま。失敗の直後に自動で取り直さない。
  await releaseList()
  const alert = (await screen.findByText(/list failed/)).closest('[role="alert"]') as HTMLElement
  expect(sendButton().disabled).toBe(true)
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  await flush()
  expect(mock.listCalls).toBe(1)
  // 手で再試行して一覧に載り、本文の取得が終わってから送れる。
  mock.history.conversations.push({ ...saved('sk1-new', '保存済みの会話'), backend: 'codex', resumable: true, turns: [savedTurn('tk1-new', '依頼N', '回答N')] })
  let releaseTurns = () => {}
  mock.turnsGate = new Promise<void>(resolve => { releaseTurns = resolve })
  await user.click(within(alert).getByRole('button', { name: '再試行' }))
  await waitFor(() => expect(mock.turnsCalls).toContain('sk1-new'))
  expect(sendButton().disabled).toBe(true)
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  expect(screen.getAllByText('回答N')).toHaveLength(1)
  await act(async () => { releaseTurns(); await new Promise(resolve => setTimeout(resolve, 0)) })
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  expect(mock.invoke.mock.calls.filter(c => c[0] === 'start_doberman_chat' || c[0] === 'send_doberman_prompt')).toHaveLength(0)
  expect(mock.listCalls).toBe(2)
  // 下書きも添付も残っている。
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('続きN')
  expect(screen.getByText('プロジェクトに保存済み')).toBeTruthy()
  fireEvent.click(sendButton())
  await waitFor(() => expect(sentTexts()).toEqual([importedPrompt('続きN', [], [SAVED])]))
  expect(starts()).toHaveLength(1)
  expect(starts()[0][1]).toEqual(expect.objectContaining({ request: expect.objectContaining({ chatKey: 'sk1-new', requireExisting: true, backend: 'codex' }) }))
})
it('#188: 一覧が未取得の間も、保存したことのない新しい会話は最初の依頼を送れる', async () => {
  const releaseList = holdList()
  mount()
  await send()
  expect(sends()).toHaveLength(1)
  await releaseList()
})
it('#189: 初回の一覧取得が失敗していても、保存したことのない新しい会話は最初の依頼を送れる', async () => {
  mock.listError = new Error('list failed')
  mount()
  await screen.findByText(/list failed/)
  await send()
  expect(mock.invoke.mock.calls.filter(c => c[0] === 'send_doberman_prompt')).toHaveLength(1)
})
it('#189・#188: 10 ターンの会話を送信で再開して 3 ターン足し、Rust が job を手放した後の送信による再開でも 13 ターンと最新の提案の版を保つ', async () => {
  const key = 'sk1-long'
  const old = Array.from({ length: 10 }, (_, i) => savedTurn(`tk1-old${i}`, `質問${i}`, `回答${i}`))
  mock.history.conversations.push({ ...saved(key, '長い会話'), backend: 'claude', resumable: true, turns: old })
  const user = userEvent.setup()
  mount()
  await user.click(await screen.findByRole('button', { name: '長い会話' }))
  typeDraft('最初の続き')
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  fireEvent.click(sendButton())
  await waitFor(() => expect(sentTexts()).toEqual(['最初の続き']))
  // 再開した会話で 3 ターン足して保存し、終える。最後のターンが更新案を出した。
  const added = [0, 1, 2].map(i => ({ turnKey: `tk1-add${i}`, prompt: `追加${i}`, text: `追加の回答${i}`, status: 'completed' as const, startedAt: 2000 + i, receivedAt: 0, sent: true, stopRequested: false,
    result: { history_persisted: true, ...(i === 2 && { proposal_revision: 'tk1-add2' }) } }))
  const first = mock.jobs[0]
  first.turns = added; first.revision++
  await screen.findByText('追加の回答2')
  mock.history.conversations[0].turns.push(...added.map(t => savedTurn(t.turnKey, t.prompt, t.text, t.result.proposal_revision)))
  first.connection = 'closed'; first.canSend = false; first.revision++
  // Rust が終えた job を手放した後の再開は、過去のターンを持たない新しい世代になる。
  const original = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation(async (command: string, args?: { request: { chatKey: string } }) => {
    if (command !== 'start_doberman_chat') return original(command, args)
    const job = { ...makeJob(args!.request.chatKey), generation: 2 }
    mock.jobs = [job]
    return structuredClone(job)
  })
  await waitFor(() => expect(mock.turnsCalls.filter(k => k === key)).toHaveLength(2))
  typeDraft('反映して')
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  expect(mock.listCalls).toBe(1)
  fireEvent.click(sendButton())
  await waitFor(() => expect(sentTexts()).toEqual(['最初の続き', '反映して']))
  expect(starts()).toHaveLength(2)
  for (let i = 0; i < 10; i++) expect(screen.getAllByText(`回答${i}`)).toHaveLength(1)
  for (let i = 0; i < 3; i++) expect(screen.getAllByText(`追加の回答${i}`)).toHaveLength(1)
  const request = sends().at(-1)![1] as { request: { proposalRevision?: string } }
  expect(request.request.proposalRevision).toBe('tk1-add2')
})
it('#188 AC-2: 保存済みの会話は、送信ボタンで同じ鍵と保存された backend で再開して一度だけ送り、接続中は再起動しない', async () => {
  mock.history.conversations.push({ ...saved('sk1-ok', '続ける会話'), resumable: true, backend: 'codex' })
  const finish = gateStart()
  mount(); fireEvent.click(await screen.findByRole('button', { name: '続ける会話' }))
  typeDraft('続き')
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  fireEvent.click(sendButton())
  expect(await screen.findByText('会話を準備中…')).toBeTruthy()
  // 連打しても二度目は起動も送信もしない。
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  await act(async () => { finish(); await Promise.resolve() })
  await waitFor(() => expect(sentTexts()).toEqual(['続き']))
  expect(starts()).toHaveLength(1)
  expect(starts()[0][1]).toEqual(expect.objectContaining({ request: expect.objectContaining({ chatKey: 'sk1-ok', requireExisting: true, backend: 'codex' }) }))
  await waitFor(() => expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(''))
  // 接続中の会話への次の送信は、再起動せずに送る。
  mock.jobs[0].turns[0].status = 'completed'; mock.jobs[0].revision++
  await screen.findByRole('button', { name: '送信' })
  typeDraft('次の依頼')
  fireEvent.click(sendButton())
  await waitFor(() => expect(sentTexts()).toEqual(['続き', '次の依頼']))
  expect(starts()).toHaveLength(1)
})
it('#188 AC-5: 再開中に停止すると、依頼は送らず下書きを残す', async () => {
  mock.history.conversations.push({ ...saved('sk1-ok', '続ける会話'), resumable: true, backend: 'claude' })
  const finish = gateStart()
  mount(); fireEvent.click(await screen.findByRole('button', { name: '続ける会話' }))
  typeDraft('止める依頼')
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  fireEvent.click(sendButton())
  fireEvent.click(await screen.findByRole('button', { name: '生成を停止' }))
  await act(async () => { finish(); await Promise.resolve() })
  await waitFor(() => expect(starts()).toHaveLength(1))
  await screen.findByRole('button', { name: '送信' })
  expect(sends()).toHaveLength(0)
  expect(mock.invoke.mock.calls.some(c => c[0] === 'stop_doberman_turn')).toBe(false)
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('止める依頼')
})
it('#188 AC-5: 再開中に別の会話へ切り替えても、依頼は元の会話にだけ一度送り、切替先の下書きと右ツリーの選択を消さない', async () => {
  mock.history.conversations.push(
    { ...saved('sk1-a', '会話A'), resumable: true, backend: 'claude' },
    { ...saved('sk1-b', '会話B'), resumable: true, backend: 'claude' },
  )
  tree.paths = ['2_Data/a.md']
  const finish = gateStart()
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話B' }))
  typeDraft('Bの下書き')
  fireEvent.click(screen.getByRole('button', { name: '会話A' }))
  typeDraft('Aへの依頼')
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  fireEvent.click(sendButton())
  await waitFor(() => expect(starts()).toHaveLength(1))
  fireEvent.click(screen.getByRole('button', { name: '会話B' }))
  await act(async () => { finish(); await Promise.resolve() })
  await waitFor(() => expect(sends()).toHaveLength(1))
  const request = sends()[0][1] as { request: { jobId: string; text: string } }
  expect(request.request.jobId).toBe('/project::sk1-a')
  expect(request.request.text).toContain('Aへの依頼')
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('Bの下書き')
  expect(tree.clear).not.toHaveBeenCalled()
})
it('can stop while start IPC is pending without sending or losing the draft', async () => {
  let finish!: (job: DobermanJob) => void
  const original = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation((command, args) => command === 'start_doberman_chat' ? new Promise<DobermanJob>(resolve => { finish = resolve }) : original(command, args))
  mount()
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '起動前の依頼' } })
  fireEvent.click(screen.getByRole('button', { name: '送信' }))
  fireEvent.click(await screen.findByRole('button', { name: '生成を停止' }))
  await act(async () => { finish(makeJob()); await Promise.resolve() })
  expect(mock.invoke.mock.calls.some(c => c[0] === 'send_doberman_prompt')).toBe(false)
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('起動前の依頼')
})

it('does not re-render historical Markdown on streaming deltas', async () => {
  mount(); await send()
  const job = mock.jobs[0]
  job.turns[0].text = '確定済みの長い回答'
  job.turns[0].status = 'completed'
  job.revision++
  await screen.findByText('確定済みの長い回答')
  await screen.findByRole('button', { name: '送信' })
  await send()
  const historicalRenders = mock.reply.mock.calls.filter(c => c[0] === '確定済みの長い回答').length
  for (const text of ['生成中1', '生成中2', '生成中3']) {
    job.turns[1].text = text; job.turns[1].status = 'streaming'; job.revision++
    await screen.findByText(text)
  }
  expect(mock.reply.mock.calls.filter(c => c[0] === '確定済みの長い回答')).toHaveLength(historicalRenders)
  expect(screen.getAllByText('確定済みの長い回答')).toHaveLength(1)
})


it('keeps an unjournaled interrupted turn before the resumed saved reply', async () => {
  const job = makeJob()
  job.turns = [
    { turnKey: 'interrupted', prompt: '中断した依頼', text: '保存前の部分回答', status: 'unconfirmed', startedAt: 1000, receivedAt: 0, sent: true, stopRequested: false },
    { turnKey: 'resumed', prompt: '再開後の依頼', text: '再開後の回答', status: 'completed', startedAt: 2000, receivedAt: 0, sent: true, stopRequested: false },
  ]
  mock.jobs = [job]
  mock.history.conversations.push({
    id: job.chatKey, chat_key: job.chatKey, at: new Date(2000).toISOString(), author: null, title: '会話A',
    turns: [{ run_id: 'resumed', at: new Date(3000).toISOString(), author: null, session_id: null, resume_session_id: null, prompt: '再開後の依頼', reply: '再開後の回答', key_context_changed: false, memory_changed: false }],
  })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  const partial = await screen.findByText('保存前の部分回答')
  const resumed = await screen.findByText('再開後の回答')
  expect(partial.compareDocumentPosition(resumed) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(screen.getAllByText('再開後の回答')).toHaveLength(1)
})

it.each([
  ['provider_rate_limited', '提供元が混み合っています。少し待ってから、同じ返事をもう一度送ってください。'],
  ['provider_error', '完了を確認できません。依頼は自動再送されません。 provider_error'],
] as const)('tells what to do next when a turn fails with %s (#32)', async (reason, note) => {
  const job = makeJob()
  job.turns = [
    { turnKey: 'failed', prompt: 'ok', text: '', status: 'failed', startedAt: 1000, receivedAt: 0, sent: true, stopRequested: false, result: { reason } },
  ]
  mock.jobs = [job]
  mock.history.conversations.push({ id: job.chatKey, chat_key: job.chatKey, at: new Date(2000).toISOString(), author: null, title: '会話A', turns: [] })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  expect(await screen.findByText(note)).toBeTruthy()
})

const openDelete = async (user: ReturnType<typeof userEvent.setup>, title: string) => {
  await user.click(await screen.findByRole('button', { name: `${title}のメニュー` }))
  await user.click(screen.getByRole('menuitem', { name: '削除' }))
}

it('deletes a conversation only from the list menu after confirmation (#2721)', async () => {
  mock.history.conversations.push(saved('sk1-a', '会話A'), saved('sk1-b', '会話B'))
  const user = userEvent.setup()
  mount(); await user.click(await screen.findByRole('button', { name: '会話A' }))
  expect(screen.queryByRole('button', { name: '会話を終了して削除' })).toBeNull()
  await openDelete(user, '会話A')
  const dialog = screen.getByRole('dialog')
  expect(within(dialog).getByText('「会話A」の履歴を削除しますか？')).toBeTruthy()
  await user.click(within(dialog).getByRole('button', { name: 'キャンセル' }))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(mock.del).not.toHaveBeenCalled()
  await openDelete(user, '会話A')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '削除' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '会話A' })).toBeNull())
  expect(mock.del).toHaveBeenCalledTimes(1)
  expect(mock.del).toHaveBeenCalledWith(expect.objectContaining({ projectDir: '/project', chatKey: 'sk1-a' }))
  expect(screen.getByRole('button', { name: '会話B' })).toBeTruthy()
})

it('keeps the conversation on screen when another one is deleted (#2721)', async () => {
  mock.history.conversations.push(saved('sk1-a', '会話A'), saved('sk1-b', '会話B'))
  const user = userEvent.setup()
  mount(); await user.click(await screen.findByRole('button', { name: '会話B' }))
  await openDelete(user, '会話A')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '削除' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '会話A' })).toBeNull())
  expect(screen.getByRole('button', { name: '会話B' }).getAttribute('aria-current')).toBe('page')
})

it('keeps the dialog open with an error when deletion fails (#2721)', async () => {
  mock.history.conversations.push(saved('sk1-a', '会話A'))
  mock.del.mockRejectedValue(new Error('locked'))
  const user = userEvent.setup()
  mount(); await openDelete(user, '会話A')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '削除' }))
  expect(await within(screen.getByRole('dialog')).findByText('会話を削除できませんでした。もう一度お試しください。')).toBeTruthy()
  expect(screen.getByRole('button', { name: '会話A', hidden: true })).toBeTruthy()
})

it('disables deletion while running (#2721)', async () => {
  const user = userEvent.setup()
  mount(); await send()
  await user.click(screen.getByRole('button', { name: '会話Aのメニュー' }))
  expect(screen.getByRole('menuitem', { name: '削除' }).getAttribute('aria-disabled')).toBe('true')
  expect(screen.getByText('実行中の会話は削除できません')).toBeTruthy()
})
it('#180 AC-2: 削除に成功しても一覧の全件は読み直さず、消した行だけを除く', async () => {
  mock.history.conversations.push(saved('sk1-a', '会話A'), saved('sk1-b', '会話B'))
  const user = userEvent.setup()
  mount(); await user.click(await screen.findByRole('button', { name: '会話B' }))
  const calls = mock.listCalls
  await openDelete(user, '会話A')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '削除' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '会話A' })).toBeNull())
  expect(mock.listCalls).toBe(calls)
  expect(screen.getByRole('button', { name: '会話B' }).getAttribute('aria-current')).toBe('page')
})
it('#180: 削除の前に始まった一覧の読み取りが後から届いても、消した行は戻らない', async () => {
  function Refresh() {
    const { refreshHistory } = useDobermanChat()
    return <button onClick={() => refreshHistory('/project')}>履歴を読取</button>
  }
  mock.history.conversations.push(saved('sk1-a', '会話A'), saved('sk1-b', '会話B'))
  const user = userEvent.setup()
  render(<DobermanChatProvider><Refresh /><DobermanPane /></DobermanChatProvider>)
  await screen.findByRole('button', { name: '会話A' })
  let release = () => {}
  mock.listGate = new Promise<void>(resolve => { release = resolve })
  await user.click(screen.getByRole('button', { name: '履歴を読取' }))
  await openDelete(user, '会話A')
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '削除' }))
  await waitFor(() => expect(mock.del).toHaveBeenCalled())
  await act(async () => { release(); await new Promise(resolve => setTimeout(resolve, 0)) })
  await waitFor(() => expect(screen.queryByText('履歴を読み込み中…')).toBeNull())
  expect(screen.queryByRole('button', { name: '会話A' })).toBeNull()
  expect(screen.getByRole('button', { name: '会話B' })).toBeTruthy()
})
it('#180 AC-1・AC-7: 別の会話が終わっても一覧の全件は読み直さず、その会話の結果だけを反映し、開いている会話・下書き・返事待ちを残す', async () => {
  const proposalKey = 'sk1-proposal'
  mock.history.conversations.push(saved('sk1-a', '開いている会話'), saved(proposalKey, 'キーコンテクストの更新案'))
  mock.ledger = { waiting: [{ kind: 'proposal', chat_key: proposalKey, consent: 'apply' }] }
  const b = makeJob('sk1-b')
  b.title = '別の会話B'
  b.turns = [{ turnKey: 'tk1-b', prompt: '依頼B', text: '', status: 'streaming', startedAt: 5000, receivedAt: 0, sent: true, stopRequested: false }]
  mock.jobs = [b]
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '開いている会話' }))
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '書きかけ' } })
  const waiting = (await screen.findAllByText('返事待ち')).length
  const calls = mock.listCalls
  const sniffs = mock.statusCalls
  b.turns[0] = { ...b.turns[0], text: '回答B', status: 'completed', result: { history_persisted: true, key_context_changed: false, memory_changed: false } }
  b.revision++
  await waitFor(() => expect(mock.statusCalls).toBeGreaterThan(sniffs))
  expect(mock.listCalls).toBe(calls)
  expect(screen.getByRole('button', { name: '開いている会話' }).getAttribute('aria-current')).toBe('page')
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('書きかけ')
  expect(screen.getAllByText('返事待ち')).toHaveLength(waiting)
  // 終わった会話を閉じてから開き直しても、同じターンは一度だけ出る。
  b.connection = 'closed'; b.revision++
  fireEvent.click(screen.getByRole('button', { name: '別の会話B' }))
  expect(await screen.findByText('回答B')).toBeTruthy()
  expect(screen.getAllByText('回答B')).toHaveLength(1)
  expect(screen.getAllByText('依頼B')).toHaveLength(1)
})
// #3384: 会話中は会話だけを出し、文書・記憶・依頼・整備はホームに置く。会話からは「戻る」でホームへ。
const withTurns = () => {
  const a = makeJob('a')
  a.turns = [{ turnKey: 't', prompt: '質問A', text: '回答A', status: 'completed', startedAt: 1, receivedAt: 0, sent: true, stopRequested: false }]
  mock.jobs = [a]
}
it('ホームに文書カード・記憶・おすすめ操作を出し、「戻る」は出さない（#3384）', async () => {
  mount()
  expect(await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
  expect(screen.getByText('記憶')).toBeTruthy()
  expect(screen.getByRole('heading', { name: /ドーベルマン/ })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '戻る' })).toBeNull()
})
it('ホームは charter.md・stakeholders.md・history.md の順に文書カードを最上部へ置き、その下におすすめ操作を出す（#3487、#3731）', async () => {
  mount()
  const charter = await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })
  const stakeholders = screen.getByRole('button', { name: 'カード 0_KeyContext/stakeholders.md' })
  const suggestions = screen.getByRole('heading', { name: 'おすすめ操作' })
  expect(charter.compareDocumentPosition(stakeholders) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(stakeholders.compareDocumentPosition(suggestions) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  // 経緯の置き場（#3731）も同じ部品で並べ、おすすめ操作より上に置く
  const history = screen.getByRole('button', { name: 'カード 0_KeyContext/history.md' })
  expect(stakeholders.compareDocumentPosition(history) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(history.compareDocumentPosition(suggestions) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
})
it('会話中は固定の段を出さず、「戻る」でホームへ戻っても実行中の会話は止めず一覧から開き直せる（#3384）', async () => {
  mount(); await send()
  expect(screen.queryByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeNull()
  expect(screen.queryByRole('heading', { name: /ドーベルマン/ })).toBeNull()
  expect(screen.queryByRole('group')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '戻る' }))
  expect(await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '戻る' })).toBeNull()
  expect(mock.invoke.mock.calls.some(([command]) => command === 'stop_doberman_turn' || command === 'close_doberman_chat')).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '会話A' }))
  expect(await screen.findByRole('button', { name: '生成を停止' })).toBeTruthy()
})
it('保存済みの会話にも「戻る」を出す（#3384）', async () => {
  mock.history.conversations.push(saved('sk1-old', '古い会話'))
  mount(); fireEvent.click(await screen.findByRole('button', { name: '古い会話' }))
  fireEvent.click(screen.getByRole('button', { name: '戻る' }))
  expect(await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
})
it('送信準備中に戻っても会話は一覧に残り、開き直すと続きが届く（#3384）', async () => {
  let finish!: (job: DobermanJob) => void
  const original = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation((command, args) => command === 'start_doberman_chat'
    ? new Promise<DobermanJob>(resolve => { finish = job => { mock.jobs.push(job); resolve(structuredClone(job)) } })
    : original(command, args))
  mount()
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '準備中の依頼' } })
  fireEvent.click(screen.getByRole('button', { name: '送信' }))
  await waitFor(() => expect(mock.invoke).toHaveBeenCalledWith('start_doberman_chat', expect.anything()))
  const chatKey = (mock.invoke.mock.calls.find(c => c[0] === 'start_doberman_chat')![1] as { request: { chatKey: string } }).request.chatKey
  fireEvent.click(screen.getByRole('button', { name: '戻る' }))
  expect(await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
  // 準備中の会話は一覧に残り、押すと開き直せる。
  fireEvent.click(screen.getByRole('button', { name: '会話を準備中…' }))
  expect(await screen.findByRole('button', { name: '戻る' })).toBeTruthy()
  await act(async () => { finish(makeJob(chatKey)) })
  await waitFor(() => expect(sentTexts()).toEqual(['準備中の依頼']))
  expect(await screen.findByText('準備中の依頼')).toBeTruthy()
})
it('最初のやり取りの送信準備が失敗してターンが無ければ、ターンの無い表示に戻る（#3114）', async () => {
  mount()
  await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })
  const base = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation(async (command: string, args?: never) => {
    if (command === 'start_doberman_chat') throw new Error('準備に失敗')
    return base(command, args)
  })
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '依頼' } })
  fireEvent.click(screen.getByRole('button', { name: '送信' }))
  await waitFor(() => expect(mock.invoke).toHaveBeenCalledWith('start_doberman_chat', expect.anything()))
  expect(await screen.findByText(/準備に失敗/)).toBeTruthy()
  expect(screen.getByRole('button', { name: 'カード 0_KeyContext/charter.md' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '戻る' })).toBeNull()
})
it('承認つきの作業の退避の入口は無い（#3308。作業は整備の中で日付で移る）', async () => {
  mount()
  await screen.findByRole('button', { name: /容量を減らす/ })
  expect(screen.queryByRole('button', { name: /片付ける/ })).toBeNull()
})
it.each([
  ['ja', 'フォルダの整理のしかたを決める', 'フォルダの整理のしかたを相談したい。まず、どのフォルダを変えたいか聞いて。'],
  ['en', 'Set folder organization rules', 'I’d like to change how files are organized. First, ask me which folder I want to change.'],
])('整理ルールの相談は押したときだけ表示言語 %s で始まり、下書きを残す', async (language, label, prompt) => {
  await i18n.changeLanguage(language)
  try {
    mount()
    fireEvent.change(await screen.findByRole('textbox'), { target: { value: '別の下書き' } })
    const button = await screen.findByRole('button', { name: label })
    expect(sentTexts()).toEqual([])
    fireEvent.click(button)
    await waitFor(() => expect(sentTexts()).toEqual([prompt]))
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('別の下書き')
  } finally {
    cleanup()
    await i18n.changeLanguage('ja')
  }
})
it('探し方の目次を作る入口も候補の一覧も出さない。古い CLI が track を返しても読まない（Issue #113 AC-7）', async () => {
  mock.status = { unreviewed: [], track: { count: 2, proposals: [{ id: 't1', kind: 'candidate', title: '定例会の決定事項', request: '会議', count: 3 }] } } as unknown as PaneStatus
  mount()
  await waitFor(() => expect(mock.statusCalls).toBeGreaterThan(0))
  expect(await screen.findByRole('button', { name: /フォルダの整理のしかたを決める/ })).toBeTruthy()
  for (const text of [/探し方/, /定例会の決定事項/]) expect(screen.queryByText(text)).toBeNull()
  expect(screen.queryByRole('button', { name: /探し方/ })).toBeNull()
})
it('おすすめ操作の「容量を減らす」でダイアログを開き、閉じられる（#3209）', async () => {
  mount()
  fireEvent.click(await screen.findByRole('button', { name: /容量を減らす/ }))
  const dialog = await screen.findByRole('dialog')
  expect(await within(dialog).findByText('消してよい候補は見つかりませんでした。')).toBeTruthy()
  fireEvent.click(within(dialog).getAllByRole('button', { name: '閉じる' }).at(-1)!)
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
})
const WORK_STALE = { unreviewed: [], sniff: { work: { incomplete: 2, absent: 2, complete: 0, tagged: 0, mismatched: 0, unreadable: 0, index: 'stale' } } } as PaneStatus
// 数えた結果が届いたことを「作業」の行で見るための件数。未整備があるだけでは行は出ない（#236）ので、目次を添える。
const WORK_INDEXED = { ...WORK_STALE, indexes: [{ target: 'work', pages: ['3_Work/ALL_INDEX.md'] }] } as PaneStatus
it('実行中の整備は会話中には出さず、「戻る」で戻ったホームで止められる（#3384・#236）', async () => {
  withTurns()
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '今すぐ整備する' }))
  expect(mock.patrol?.manual).toBe(true)
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  expect(await screen.findByText('回答A')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '今すぐ整備する' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '戻る' }))
  const section = await screen.findByRole('region', { name: '整備' })
  expect(within(section).getByText('整備中')).toBeTruthy()
  fireEvent.click(within(section).getByRole('button', { name: '停止' }))
  expect(within(section).getAllByText('停止中…').length).toBeGreaterThan(0)
})
it.each([
  ['手動', true],
  ['自動', false],
])('#236 AC-5: %sの一括整備が終わると右のツリーを読み直させる（#3258）', async (_name, manual) => {
  mock.due = !manual
  mount()
  if (manual) fireEvent.click(await screen.findByRole('button', { name: '今すぐ整備する' }))
  await waitFor(() => expect(mock.patrol?.manual ?? false).toBe(manual))
  expect(mock.refreshTree).not.toHaveBeenCalled()
  await act(async () => { mock.patrol!.onClose() })
  await waitFor(() => expect(mock.refreshTree).toHaveBeenCalledTimes(1))
})

// --- 添付（#3357） ---------------------------------------------------------------
const SAVED = { id: 'img', relPath: '2_Data/ChatAttachments/img/clip.png', name: 'clip.png', bytes: 5, mime: 'image/png' }
const pasteImage = async () => {
  // 実装と同じく、保存結果の id は取り込みの id を返す。
  importAttachmentMock.mockImplementationOnce(async (_dir: string, id: string) => ({ ...SAVED, id }))
  const image = new File(['image'], 'clip.png', { type: 'image/png' })
  expect(fireEvent.paste(screen.getByRole('textbox'), { clipboardData: { files: [image], items: [], getData: () => '' } })).toBe(false)
  await screen.findByText('プロジェクトに保存済み')
}
const sentTexts = () => mock.invoke.mock.calls.filter(c => c[0] === 'send_doberman_prompt').map(c => (c[1] as { request: { text: string } }).request.text)
const appLogs = () => mock.invoke.mock.calls.filter(c => c[0] === 'app_log_write').map(c => (c[1] as { message: string }).message)

it('右ツリーの選択と貼り付けた画像を依頼文に組み込み、送ったら選択と下書きを消す（#3357 AC-6・AC-12・AC-13）', async () => {
  tree.paths = ['0_KeyContext/charter.md']
  tree.clear.mockImplementation(() => { tree.paths = [] })
  mount()
  expect(await screen.findByRole('button', { name: 'charter.md を添付から外す' })).toBeTruthy()
  await pasteImage()
  expect(importAttachmentMock).toHaveBeenCalledWith('/project', expect.any(String), expect.any(File), 1, 5)
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '相談' } })
  fireEvent.click(screen.getByRole('button', { name: '送信' }))
  await waitFor(() => expect(sentTexts()).toEqual([importedPrompt('相談', ['0_KeyContext/charter.md'], [SAVED])]))
  await waitFor(() => expect(screen.queryByText('プロジェクトに保存済み')).toBeNull())
  expect(tree.clear).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('button', { name: 'charter.md を添付から外す' })).toBeNull()
  // 発話は依頼文と添付チップに分けて出す。「対象パス:」の列挙は出さない。
  expect(await screen.findByText('相談')).toBeTruthy()
  expect(screen.queryByText(/対象パス:/)).toBeNull()
  expect(screen.getByTitle('0_KeyContext/charter.md')).toBeTruthy()
  expect(screen.getByTitle(SAVED.relPath)).toBeTruthy()
  const id = importAttachmentMock.mock.calls[0][1] as string
  expect(appLogs()).toEqual(expect.arrayContaining([
    `[chat_attachment] status=saved import_id=${id} bytes=5`,
    `[chat_attachment] status=attached import_id=${id}`,
  ]))
})

it('画像だけでも送れ、保存が終わるまでは送れない（#3357 AC-7・AC-12）', async () => {
  mount()
  await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })
  let finish!: (value: typeof SAVED) => void
  importAttachmentMock.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  fireEvent.paste(screen.getByRole('textbox'), { clipboardData: { files: [new File(['image'], 'clip.png', { type: 'image/png' })], items: [], getData: () => '' } })
  await screen.findByText('保存中')
  expect((screen.getByRole('button', { name: '送信' }) as HTMLButtonElement).disabled).toBe(true)
  await act(async () => finish(SAVED))
  const sendButton = screen.getByRole('button', { name: '送信' }) as HTMLButtonElement
  expect(sendButton.disabled).toBe(false)
  fireEvent.click(sendButton)
  await waitFor(() => expect(sentTexts()).toEqual([importedPrompt('', [], [SAVED])]))
  expect(sentTexts()[0]).toContain('添付資料の内容を確認してください。')
})

it('対応していない形式は理由つきで拒み、送信に含めない（#3357 AC-5）', async () => {
  mount()
  await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })
  fireEvent.paste(screen.getByRole('textbox'), { clipboardData: { files: [new File(['x'], 'a.exe')], items: [], getData: () => '' } })
  expect(await screen.findByText('失敗: unsupported_file_type')).toBeTruthy()
  expect(importAttachmentMock).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'a.exe を添付から外す' }))
  expect(screen.queryByText('失敗: unsupported_file_type')).toBeNull()
})

it('定型の「フォルダの整理のしかたを決める」には右ツリーの選択も添付も混ぜず、選択を残す（#3357 AC-9・AC-12）', async () => {
  tree.paths = ['0_KeyContext/charter.md']
  mount()
  await pasteImage()
  fireEvent.click(await screen.findByRole('button', { name: /フォルダの整理のしかたを決める/ }))
  await waitFor(() => expect(sentTexts()).toHaveLength(1))
  expect(sentTexts()[0]).toMatch(/^フォルダの整理のしかたを相談したい/)
  expect(sentTexts()[0]).not.toContain('対象パス:')
  expect(tree.clear).not.toHaveBeenCalled()
  expect(screen.getByText('プロジェクトに保存済み')).toBeTruthy()
})

it('添付の下書きは会話ごとに分かれ、戻ると残っている（#3357 AC-10）', async () => {
  withTurns()
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  await pasteImage()
  fireEvent.click(screen.getByRole('button', { name: '新しい会話' }))
  await screen.findByRole('button', { name: 'カード 0_KeyContext/charter.md' })
  expect(screen.queryByText('プロジェクトに保存済み')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '会話A' }))
  expect(await screen.findByText('プロジェクトに保存済み')).toBeTruthy()
})

it('起動中に停止して送れなかったときは、文章と同じく添付の下書きと右ツリーの選択を残す（#3357）', async () => {
  let finish!: (job: DobermanJob) => void
  const original = mock.invoke.getMockImplementation()!
  mock.invoke.mockImplementation((command, args) => command === 'start_doberman_chat' ? new Promise<DobermanJob>(resolve => { finish = resolve }) : original(command, args))
  tree.paths = ['0_KeyContext/charter.md']
  mount()
  await screen.findByRole('button', { name: 'charter.md を添付から外す' })
  await pasteImage()
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '起動前の依頼' } })
  fireEvent.click(screen.getByRole('button', { name: '送信' }))
  fireEvent.click(await screen.findByRole('button', { name: '生成を停止' }))
  await act(async () => { finish(makeJob()); await Promise.resolve() })
  expect(sentTexts()).toEqual([])
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('起動前の依頼')
  expect(screen.getByText('プロジェクトに保存済み')).toBeTruthy()
  expect(tree.clear).not.toHaveBeenCalled()
  expect(appLogs().some(line => line.includes('status=attached'))).toBe(false)
})

it('記録された依頼文の「対象パス:」は添付チップとして出す（#3357 AC-8）', async () => {
  withTurns()
  mock.jobs[0].turns[0].prompt = '質問A\n\n対象パス:\n- 2_Data/memo.md'
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
  expect(await screen.findByText('質問A')).toBeTruthy()
  expect(screen.getByTitle('2_Data/memo.md')).toBeTruthy()
  expect(screen.queryByText(/対象パス:/)).toBeNull()
})
it('ホームに 2 ファイルの合計の字数と文字数上限を出し、文字数上限を超えた方だけ超過と分かる（#3677 AC-19）', async () => {
  const size = (total: number) => ({ files: { 'charter.md': total - 1000, 'stakeholders.md': 1000 }, total, limit: 5000, over: total > 5000, unreadable: [] })
  mock.status = { unreviewed: [], key_context: size(5000) }
  mount()
  expect(await screen.findByText('2 ファイルの合計 5,000 字（文字数上限 5,000 字）')).toBeTruthy()
  expect(screen.queryByText(/文字数上限を超えています/)).toBeNull()
  cleanup()
  mock.status = { unreviewed: [], key_context: size(5001) }
  mount()
  expect(await screen.findByText('2 ファイルの合計 5,001 字（文字数上限 5,000 字）')).toBeTruthy()
  expect(screen.getByText(/文字数上限を超えています/)).toBeTruthy()
})
it('ホームで charter.md を保存したら、開き直さずに合計の字数を取り直す（#3677 AC-20）', async () => {
  mock.status = { unreviewed: [], key_context: { files: { 'charter.md': 100 }, total: 100, limit: 5000, over: false, unreadable: [] } }
  mount()
  expect(await screen.findByText('2 ファイルの合計 100 字（文字数上限 5,000 字）')).toBeTruthy()
  mock.status = { unreviewed: [], key_context: { files: { 'charter.md': 250 }, total: 250, limit: 5000, over: false, unreadable: [] } }
  fireEvent.click(screen.getByRole('button', { name: '保存 0_KeyContext/charter.md' }))
  expect(await screen.findByText('2 ファイルの合計 250 字（文字数上限 5,000 字）')).toBeTruthy()
})
it('文字数上限を超えた版の整理の提案を、開いたときに裏で作り、整備の「キーコンテクスト」から開ける（#3735 AC-5・AC-8）', async () => {
  const over = { files: { 'charter.md': 6000 }, total: 6000, limit: 5000, over: true, unreadable: [] }
  mock.status = { unreviewed: [], key_context: over }
  mock.ledger = { waiting: [] }
  focus.projectPath = '/project'
  focus.startProposal.mockResolvedValue({
    status: 'no_proposal', waiting: [],
    tidy_start: { chat_key: 'sk1-tidy', text: 'キーコンテクストが文字数上限を超えています。整理の案を示してください' },
  })
  mount()
  expect(await screen.findByText('整理の案を作成中…')).toBeTruthy()
  await waitFor(() => expect(sentTexts()).toEqual(['キーコンテクストが文字数上限を超えています。整理の案を示してください']))
  const sent = mock.invoke.mock.calls.find(c => c[0] === 'send_doberman_prompt')![1] as { request: { contextProposal?: boolean } }
  expect(sent.request.contextProposal).toBeUndefined()  // 更新案ではなく、ふつうの会話のターン
  expect(screen.queryByText('更新提案はありません')).toBeNull()
  expect(screen.getByText(/ドーベルマンの整理の提案は、下の「整備」から見られます/)).toBeTruthy()

  mock.ledger = { waiting: [{ kind: 'tidy', chat_key: 'sk1-tidy', consent: 'reply' }] }
  const job = mock.jobs[0]
  job.turns[0] = { ...job.turns[0], text: '整理の案です', status: 'completed', sent: true, result: { history_persisted: true } }
  job.revision++
  expect(await screen.findByText('確認待ち')).toBeTruthy()
  expect(screen.queryByText('整理の案を作成中…')).toBeNull()
  expect(screen.queryByText('更新提案はありません')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '整理の提案を見る' }))
  expect(await screen.findByText('整理の案です')).toBeTruthy()
})
it('整理案を作れなかったら、字数の案内は整備欄の案を見るよう勧めず、新しい会話での依頼を勧める（#260）', async () => {
  mock.status = { unreviewed: [], key_context: { files: { 'charter.md': 6000 }, total: 6000, limit: 5000, over: true, unreadable: [] } }
  mock.ledger = { waiting: [] }
  focus.projectPath = '/project'
  focus.startProposal.mockResolvedValue({ status: 'no_proposal', waiting: [], tidy_start: { chat_key: 'sk1-tidy', text: '整理して' } })
  mount()
  expect(await screen.findByText(/下の「整備」から見られます/)).toBeTruthy()
  await waitFor(() => expect(sentTexts()).toEqual(['整理して']))
  const job = mock.jobs[0]
  job.turns[0] = { ...job.turns[0], status: 'failed' }
  job.revision++
  expect(await screen.findByText(/整理の案を作成できませんでした/)).toBeTruthy()
  expect(screen.queryByText(/下の「整備」から見られます/)).toBeNull()
  expect(screen.getByText(/新しい会話で依頼すると/)).toBeTruthy()
})
it('確認済みの案件に戻っても、整備の件数は 0 件と出さず、判定が数えた字数と返事待ちの提案を出す（#224 AC-2・AC-3、#237）', async () => {
  mock.dueReason = 'recently_checked'
  mock.status = { unreviewed: [], sniff: { minutes: { incomplete: 9 } } } as unknown as PaneStatus
  focus.startProposal.mockResolvedValue({
    status: 'no_proposal', waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply', revision: 'r1' }],
    key_context: { files: { 'charter.md': 5200 }, total: 5200, limit: 5000, over: true, unreadable: [] },
  })
  mount()
  expect(await screen.findByText('2 ファイルの合計 5,200 字（文字数上限 5,000 字）')).toBeTruthy()
  expect(screen.getByText(/文字数上限を超えています/)).toBeTruthy()
  expect(await screen.findByText('確認待ち')).toBeTruthy()
  await act(async () => {})
  // 整備欄は資料を数えない読み取りで 1 回だけ読む（#237）。字数は読み取りが運ばないので判定の字数が残る。
  expect(mock.statusCalls).toBe(1)
  expect(screen.getByText('2 ファイルの合計 5,200 字（文字数上限 5,000 字）')).toBeTruthy()
  const section = screen.getByRole('region', { name: '整備' })
  expect(within(section).queryByText('議事録')).toBeNull()
  expect(within(section).queryByText(/0 件|0件/)).toBeNull()
})
it('整理の提案が無いとき、文字数上限を超えた警告は新しい会話で提案されると案内する（#3735）', async () => {
  mock.status = { unreviewed: [], key_context: { files: { 'charter.md': 6000 }, total: 6000, limit: 5000, over: true, unreadable: [] } }
  mount()
  expect(await screen.findByText(/新しい会話で依頼すると、ドーベルマンが最初の返事で整理を提案します/)).toBeTruthy()
})
it('更新案に「反映して」と返したら、開き直さずに提案の要否を 1 回判定し直し、整理の会話を始める（#3735 B・#258 AC-3）', async () => {
  focus.projectPath = '/project'
  focus.startProposal
    .mockResolvedValueOnce({ status: 'no_proposal', waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply' }] })
    .mockResolvedValueOnce({ status: 'no_proposal', waiting: [], tidy_start: { chat_key: 'sk1-tidy', text: '整理の案を示してください' } })
  mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply' }] }
  mount()
  expect(await screen.findByText('「反映して」と返すと、この案のとおりに書き換えます')).toBeTruthy()
  await waitFor(() => expect(focus.startProposal).toHaveBeenCalledTimes(1))
  const answered = makeJob('sk1-proposal')
  answered.turns = [{ turnKey: 'tk1-answer', prompt: '反映して', text: '合意した変更を反映しました。', status: 'completed', startedAt: 1, receivedAt: 1, sent: true, stopRequested: false, result: { proposal_outcome: 'applied' } }]
  mock.jobs.push(answered)
  mock.ledger = { waiting: [] }
  await waitFor(() => expect(focus.startProposal).toHaveBeenCalledTimes(2))
  // 返事の後は手動と同じ判定（議事録も読む）で、起動の理由だけを reply として渡す（#258。#249 の整理だけの判定を置き換え）
  expect(focus.startProposal.mock.calls[1][0]).toEqual({ repoRoot: expect.anything(), projectDir: '/project', trigger: 'reply' })
  await waitFor(() => expect(sentTexts()).toContain('整理の案を示してください'))
  // 同じターンの snapshot が届き直しても重ねて判定しない
  answered.revision++
  await act(async () => {})
  expect(focus.startProposal).toHaveBeenCalledTimes(2)
})
it('整理案への最初の返事が終わったら 1 回だけ判定し直す。失敗した返事・反映できなかった返事では判定しない（#258 AC-3・AC-5）', async () => {
  focus.projectPath = '/project'
  mount()
  await waitFor(() => expect(focus.startProposal).toHaveBeenCalledTimes(1))
  const turn = (turnKey: string, result: NonNullable<DobermanJob['turns'][number]['result']>) =>
    ({ turnKey, prompt: '返事', text: '', status: 'completed' as const, startedAt: 1, receivedAt: 1, sent: true, stopRequested: false, result })
  const failed = makeJob('sk1-proposal')
  failed.turns = [turn('tk1-failed', { history_persisted: true })]  // 書き込みに失敗・版の不一致は proposal_outcome を持たない
  mock.jobs.push(failed)
  const tidy = makeJob('sk1-tidy')
  tidy.turns = [turn('tk1-tidy', { history_persisted: true, proposal_outcome: 'tidy_answered' })]
  mock.jobs.push(tidy)
  await waitFor(() => expect(focus.startProposal).toHaveBeenCalledTimes(2))
  expect(focus.startProposal.mock.calls[1][0]).toMatchObject({ projectDir: '/project', trigger: 'reply' })
  tidy.turns.push(turn('tk1-chat', { history_persisted: true }))  // その後の雑談
  tidy.revision++
  await act(async () => {})
  expect(focus.startProposal).toHaveBeenCalledTimes(2)
})
it('整理の提案には、返事をすると Doberman が書き換えると添える（#3735）', async () => {
  mock.ledger = { waiting: [{ kind: 'tidy', chat_key: 'sk1-tidy', consent: 'reply' }] }
  mount()
  expect(await screen.findByText('確認待ち')).toBeTruthy()
  expect(screen.getByText('返事をすると、ドーベルマンが合意した分だけ書き換えます')).toBeTruthy()
})

// タブの数字は、整備の「キーコンテクスト」から開ける返事待ちの依頼の件数（Issue #121）。
// タブの組み方と説明の出方はパネルのテスト（ai-agent-panel.presentation.test.tsx）が持つ。ここは件数と文言だけを見る。
function TabWithBadge() {
  const { refreshOverview } = useDobermanChat()
  const notice = useDobermanTabNotice('/project')
  return <>
    {notice.count > 0 && <span aria-label={notice.label}>{notice.count}</span>}
    <button onClick={() => refreshOverview('/project')}>状態を読取</button>
  </>
}
const mountWithTab = () => render(<DobermanChatProvider><TabWithBadge /><DobermanPane /></DobermanChatProvider>)
const tabBadge = (count: number) => screen.queryByLabelText(`確認待ちの依頼 ${count} 件`)
const PROPOSAL_WAITING = { kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply' } as const
const TIDY_WAITING = { kind: 'tidy', chat_key: 'sk1-tidy', consent: 'reply' } as const
const rereadLedger = async (waiting: DobermanProposalLedger['waiting']) => {
  const before = mock.statusCalls
  mock.ledger = { waiting }
  fireEvent.click(screen.getByRole('button', { name: '状態を読取' }))
  await waitFor(() => expect(mock.statusCalls).toBeGreaterThan(before))
}
it('Issue #121 AC-3: 議事録が 13 件でも、タブの数字は返事待ちの更新案と整理案の件数で、カードの確認操作の数と一致する', async () => {
  mock.status = { unreviewed: Array.from({ length: 13 }, (_, i) => ({ path: `1_Communication/Minutes/${i}.md`, kind: 'new' as const })) }
  mock.ledger = { waiting: [PROPOSAL_WAITING, TIDY_WAITING] }
  mountWithTab()
  expect((await screen.findByLabelText('確認待ちの依頼 2 件')).textContent).toBe('2')
  expect(screen.getByRole('button', { name: '提案を見る' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '整理の提案を見る' })).toBeTruthy()

  await rereadLedger([PROPOSAL_WAITING])
  await waitFor(() => expect(tabBadge(1)?.textContent).toBe('1'))
  expect(screen.getByRole('button', { name: '提案を見る' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '整理の提案を見る' })).toBeNull()

  await rereadLedger([TIDY_WAITING])
  await waitFor(() => expect(screen.queryByRole('button', { name: '提案を見る' })).toBeNull())
  expect(tabBadge(1)?.textContent).toBe('1')
  expect(screen.getByRole('button', { name: '整理の提案を見る' })).toBeTruthy()
})
it('Issue #121 AC-4: 作成中の依頼は数えず、返事待ちの間だけタブの数字とカードの確認操作に出す', async () => {
  mock.status = { unreviewed: [{ path: '1_Communication/Minutes/a.md', kind: 'new' }] }
  mock.ledger = { waiting: [] }
  focus.projectPath = '/project'
  focus.startProposal.mockResolvedValue({ status: 'checking', chat_key: 'automatic', title: 'キーコンテクストの更新案' })
  mountWithTab()
  // 作成中: カードは出るが、開いて返事ができないので数えない。
  await waitFor(() => expect(mock.jobs[0]?.turns[0]?.status).toBe('submitted'))
  expect(screen.queryByRole('button', { name: '提案を見る' })).toBeNull()
  expect(screen.queryByLabelText(/確認待ちの依頼/)).toBeNull()

  // 返事待ち
  const job = mock.jobs[0]
  mock.ledger = { waiting: [{ kind: 'proposal', chat_key: job.chatKey, consent: 'apply' }] }
  job.turns[0] = { ...job.turns[0], text: '提案の内容', status: 'completed', result: { history_persisted: true, proposal_outcome: 'published', proposal_revision: job.turns[0].turnKey } }
  job.revision++
  expect(await screen.findByRole('button', { name: '提案を見る' })).toBeTruthy()
  expect(tabBadge(1)?.textContent).toBe('1')

  // 回答済み
  await rereadLedger([])
  await waitFor(() => expect(screen.queryByRole('button', { name: '提案を見る' })).toBeNull())
  expect(screen.queryByLabelText(/確認待ちの依頼/)).toBeNull()
})
it('Issue #121: 返事待ちの依頼が無ければ、議事録が残っていてもタブで知らせる件数は 0 件', async () => {
  mock.status = { unreviewed: [{ path: '1_Communication/Minutes/a.md', kind: 'new' }] }
  mock.ledger = { waiting: [] }
  mountWithTab()
  await waitFor(() => expect(mock.statusCalls).toBeGreaterThan(0))
  expect(screen.queryByLabelText(/確認待ちの依頼/)).toBeNull()
})

// #183: 一覧は本文を持たず、開始の年月でまとめる。本文は選んだ会話だけ読み、読込済みなら再利用する。
describe('#183 一覧の年月まとめと本文の遅延読込', () => {
  // 年月の分類を固定するため、日付だけを 2026-06-15 に止める（タイマーは本物）。
  beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date('2026-06-15T12:00:00+09:00')) })
  afterEach(() => { vi.useRealTimers() })
  const conversation = (id: string, title: string, startedAt: string, extra: Partial<DobermanSavedTurn> = {}): SavedConversation => ({
    ...saved(id, title), started_at: startedAt, at: startedAt,
    turns: [{ run_id: `${id}-r`, at: startedAt, author: null, session_id: null, resume_session_id: null, prompt: `${title}の依頼`, reply: `${title}の回答`, key_context_changed: false, memory_changed: false, ...extra }],
  })
  const groupButton = (label: string) => screen.getByRole('button', { name: new RegExp(`^${label}\\d+$`) })

  it('AC-2: 当月だけを開き、過去月・前年は畳む。月越しの会話は開始月に一度だけ出し、開いても本文は読まない', async () => {
    mock.history.conversations.push(
      conversation('sk1-now', '今月の会話', '2026-06-03T10:00:00+09:00'),
      { ...conversation('sk1-cross', '月越しの会話', '2026-05-31T23:00:00+09:00'), at: '2026-06-01T09:00:00+09:00' },
      conversation('sk1-april', '四月の会話', '2026-04-10T10:00:00+09:00'),
      conversation('sk1-last', '昨年の会話', '2025-11-02T10:00:00+09:00'),
    )
    mount()
    expect(await screen.findByRole('button', { name: '今月の会話' })).toBeTruthy()
    for (const title of ['月越しの会話', '四月の会話', '昨年の会話']) expect(screen.queryByRole('button', { name: title })).toBeNull()
    expect(groupButton('2026年5月').getAttribute('aria-expanded')).toBe('false')
    expect(groupButton('2025年').getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(groupButton('2026年5月'))
    fireEvent.click(groupButton('2026年4月'))
    fireEvent.click(groupButton('2025年'))
    fireEvent.click(groupButton('2025年11月'))
    expect(screen.getAllByRole('button', { name: '月越しの会話' })).toHaveLength(1)
    expect(screen.getByRole('button', { name: '四月の会話' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '昨年の会話' })).toBeTruthy()
    expect(mock.turnsCalls).toEqual([])
  })

  it('AC-3: 過去月の返事待ちは畳んだ月の外に一度だけ出し、解けたら開始月へ戻る', async () => {
    mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply' }, { kind: 'tidy', chat_key: 'sk1-tidy', consent: 'reply' }] }
    mock.history.conversations.push(
      conversation('sk1-proposal', '四月の更新案', '2026-04-10T10:00:00+09:00'),
      conversation('sk1-tidy', '四月の整理', '2026-04-11T10:00:00+09:00'),
    )
    mountWithTab()
    expect(await screen.findByRole('button', { name: '四月の更新案 返事待ち' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '四月の整理 返事待ち' })).toBeTruthy()
    // 両方とも上に出ているので、四月のまとまりは無い（重ねて出さない）。
    expect(screen.queryByRole('button', { name: /^2026年4月/ })).toBeNull()
    await rereadLedger([])
    await waitFor(() => expect(screen.queryByRole('button', { name: /四月の更新案/ })).toBeNull())
    fireEvent.click(groupButton('2026年4月'))
    expect(screen.getAllByRole('button', { name: '四月の更新案' })).toHaveLength(1)
  })

  it('AC-3: 本文と版が揃うまで再開も送信もできず、揃った後の返信は送信で再開して表示中の版で送る', async () => {
    mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-proposal', consent: 'apply', revision: 'tk1-shown' }] }
    mock.history.conversations.push({ ...conversation('sk1-proposal', '更新案', '2026-04-10T10:00:00+09:00', { proposal_revision: 'tk1-shown' }), resumable: true, backend: 'claude' })
    let release!: () => void
    mock.turnsGate = new Promise(resolve => { release = resolve })
    mount()
    fireEvent.click(await screen.findByRole('button', { name: '更新案 返事待ち' }))
    expect(await screen.findByText('会話を読み込み中…')).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '反映して' } })
    expect((screen.getByRole('button', { name: '送信' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
    expect(mock.invoke.mock.calls.some(c => c[0] === 'start_doberman_chat')).toBe(false)
    await act(async () => { release(); await Promise.resolve() })
    expect(await screen.findByText('更新案の回答')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '送信' }))
    await waitFor(() => expect(sentTexts()).toEqual(['反映して']))
    const request = mock.invoke.mock.calls.find(c => c[0] === 'send_doberman_prompt')![1] as { request: { proposalRevision?: string } }
    expect(request.request.proposalRevision).toBe('tk1-shown')
  })

  it('AC-4: A→B→A は選んだ会話の本文だけを読み、読込済みは再利用する。失敗は再試行で読み直す', async () => {
    mock.history.conversations.push(conversation('sk1-a', '会話A', '2026-06-02T10:00:00+09:00'), conversation('sk1-b', '会話B', '2026-06-03T10:00:00+09:00'), conversation('sk1-c', '会話C', '2026-06-04T10:00:00+09:00'))
    mount()
    fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
    expect(await screen.findByText('会話Aの回答')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '会話B' }))
    expect(await screen.findByText('会話Bの回答')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '会話A' }))
    expect(await screen.findByText('会話Aの回答')).toBeTruthy()
    expect(mock.turnsCalls).toEqual(['sk1-a', 'sk1-b'])
    mock.turnsError = new Error('read_failed')
    fireEvent.click(screen.getByRole('button', { name: '会話C' }))
    expect(await screen.findByText(/会話履歴を読み込めませんでした/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '再試行' }))
    expect(await screen.findByText('会話Cの回答')).toBeTruthy()
    expect(mock.turnsCalls).toEqual(['sk1-a', 'sk1-b', 'sk1-c', 'sk1-c'])
  })

  it('AC-4: 遅れて届いた本文は、その後に開いた別の会話に混ざらない', async () => {
    mock.history.conversations.push(conversation('sk1-a', '会話A', '2026-06-02T10:00:00+09:00'), conversation('sk1-b', '会話B', '2026-06-03T10:00:00+09:00'))
    let release!: () => void
    mock.turnsGate = new Promise(resolve => { release = resolve })
    mount()
    fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
    fireEvent.click(screen.getByRole('button', { name: '会話B' }))
    expect(await screen.findByText('会話Bの回答')).toBeTruthy()
    await act(async () => { release(); await Promise.resolve() })
    expect(screen.queryByText('会話Aの回答')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '会話A' }))
    expect(await screen.findByText('会話Aの回答')).toBeTruthy()
    expect(screen.queryByText('会話Bの回答')).toBeNull()
  })

  function Refresh() {
    const { refreshHistory } = useDobermanChat()
    return <button onClick={() => refreshHistory('/project')}>履歴を読取</button>
  }
  const turnOf = (runId: string, at: string, reply: string, revision: string): DobermanSavedTurn => ({
    run_id: runId, at, author: null, session_id: null, resume_session_id: null, prompt: '依頼', reply, key_context_changed: false, memory_changed: false, proposal_revision: revision,
  })
  const trySend = (text: string) => {
    fireEvent.change(screen.getByRole('textbox'), { target: { value: text } })
    fireEvent.click(screen.getByRole('button', { name: '送信' }))
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
  }
  const sentRevisions = () => mock.invoke.mock.calls.filter(c => c[0] === 'send_doberman_prompt').map(c => (c[1] as { request: { proposalRevision?: string } }).request.proposalRevision)

  it('レビュー 1: 一覧の更新後の読み直し中は、前回の本文が見えていても再開・送信しない。届いた後は新しい版で送る', async () => {
    mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-p', consent: 'apply', revision: 'tk1-old' }] }
    mock.history.conversations.push({ ...saved('sk1-p', '更新案'), started_at: '2026-06-02T10:00:00+09:00', resumable: true, backend: 'claude',
      turns: [turnOf('r1', '2026-06-02T10:00:00+09:00', '古い案', 'tk1-old')] })
    render(<DobermanChatProvider><Refresh /><DobermanPane /></DobermanChatProvider>)
    fireEvent.click(await screen.findByRole('button', { name: '更新案 返事待ち' }))
    expect(await screen.findByText('古い案')).toBeTruthy()
    // 再開前の読み直し中: 送信ボタンからもキーボードからも再開しない。
    mock.history.conversations[0].turns.push(turnOf('r2', '2026-06-03T10:00:00+09:00', '新しい案', 'tk1-new'))
    let release!: () => void
    mock.turnsGate = new Promise(resolve => { release = resolve })
    fireEvent.click(screen.getByRole('button', { name: '履歴を読取' }))
    await waitFor(() => expect(mock.turnsCalls).toEqual(['sk1-p', 'sk1-p']))
    expect(screen.getByText('古い案')).toBeTruthy()
    trySend('最初の返事')
    expect(mock.invoke.mock.calls.some(c => c[0] === 'start_doberman_chat')).toBe(false)
    await act(async () => { release(); await Promise.resolve() })
    expect(await screen.findByText('新しい案')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '送信' }))
    await waitFor(() => expect(sentTexts()).toEqual(['最初の返事']))
    expect(sentRevisions()).toEqual(['tk1-new'])
    mock.jobs[0].turns[0].status = 'completed'; mock.jobs[0].revision++
    await screen.findByRole('button', { name: '送信' })
    // 再開後の読み直し中: 送信ボタンからもキーボードからも送らない。
    mock.history.conversations[0].turns.push(turnOf('r3', '2026-06-04T10:00:00+09:00', '最新の案', 'tk1-latest'))
    mock.turnsGate = new Promise(resolve => { release = resolve })
    fireEvent.click(screen.getByRole('button', { name: '履歴を読取' }))
    await waitFor(() => expect(mock.turnsCalls).toHaveLength(3))
    trySend('反映して')
    expect(sentTexts()).toEqual(['最初の返事'])
    await act(async () => { release(); await Promise.resolve() })
    expect(await screen.findByText('最新の案')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '送信' }))
    await waitFor(() => expect(sentTexts()).toEqual(['最初の返事', '反映して']))
    expect(sentRevisions()).toEqual(['tk1-new', 'tk1-latest'])
  })

  it('レビュー 2: 対象の最新ターンが欠けたら、読めた本文は見せつつ警告し、再試行で揃うまで再開しない', async () => {
    mock.history.conversations.push({ ...saved('sk1-p', '会話P'), started_at: '2026-06-02T10:00:00+09:00', resumable: true, backend: 'claude',
      turns: [turnOf('r1', '2026-06-02T10:00:00+09:00', '一つ目', 'tk1-a'), turnOf('r2', '2026-06-03T10:00:00+09:00', '二つ目', 'tk1-b')] })
    mock.turnsIncomplete = 'sk1-p'
    mount()
    fireEvent.click(await screen.findByRole('button', { name: '会話P' }))
    expect(await screen.findByText('一つ目')).toBeTruthy()
    expect(screen.queryByText('二つ目')).toBeNull()
    expect(screen.getByText(/会話履歴の一部を読み込めませんでした/)).toBeTruthy()
    trySend('続き')
    expect((screen.getByRole('button', { name: '送信' }) as HTMLButtonElement).disabled).toBe(true)
    expect(mock.invoke.mock.calls.some(c => c[0] === 'start_doberman_chat')).toBe(false)
    // 自動では読み直さない（同じ一覧の行のまま繰り返し読まない）。
    expect(mock.turnsCalls).toEqual(['sk1-p'])
    fireEvent.click(screen.getByRole('button', { name: '再試行' }))
    expect(await screen.findByText('二つ目')).toBeTruthy()
    expect(screen.queryByText(/会話履歴の一部を読み込めませんでした/)).toBeNull()
    await waitFor(() => expect((screen.getByRole('button', { name: '送信' }) as HTMLButtonElement).disabled).toBe(false))
  })

  it('レビュー 2: 別の会話の欠けは、開いている会話の再開を止めない', async () => {
    mock.history.conversations.push(
      { ...saved('sk1-a', '会話A'), started_at: '2026-06-02T10:00:00+09:00', resumable: true, backend: 'claude', turns: [turnOf('a1', '2026-06-02T10:00:00+09:00', 'Aの本文', 'tk1-a')] },
      { ...saved('sk1-b', '会話B'), started_at: '2026-06-03T10:00:00+09:00', resumable: true, backend: 'claude', turns: [turnOf('b1', '2026-06-03T10:00:00+09:00', 'Bの本文', 'tk1-b')] },
    )
    mock.turnsIncomplete = 'sk1-b'
    mount()
    fireEvent.click(await screen.findByRole('button', { name: '会話A' }))
    expect(await screen.findByText('Aの本文')).toBeTruthy()
    expect(screen.queryByText(/会話履歴の一部を読み込めませんでした/)).toBeNull()
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '続き' } })
    await waitFor(() => expect((screen.getByRole('button', { name: '送信' }) as HTMLButtonElement).disabled).toBe(false))
  })

  it('#188 AC-4: 再開を待つ間に本文が読み直しに入ったら送らず、読み終えて押し直した版でだけ送る', async () => {
    mock.ledger = { waiting: [{ kind: 'proposal', chat_key: 'sk1-p', consent: 'apply', revision: 'tk1-old' }] }
    mock.history.conversations.push({ ...saved('sk1-p', '更新案'), started_at: '2026-06-02T10:00:00+09:00', resumable: true, backend: 'claude',
      turns: [turnOf('r1', '2026-06-02T10:00:00+09:00', '古い案', 'tk1-old')] })
    const finish = gateStart()
    render(<DobermanChatProvider><Refresh /><DobermanPane /></DobermanChatProvider>)
    fireEvent.click(await screen.findByRole('button', { name: '更新案 返事待ち' }))
    expect(await screen.findByText('古い案')).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '反映して' } })
    fireEvent.click(screen.getByRole('button', { name: '送信' }))
    await waitFor(() => expect(mock.invoke.mock.calls.some(c => c[0] === 'start_doberman_chat')).toBe(true))
    // 再開を待つ間に一覧が更新され、本文の読み直しに入る。
    mock.history.conversations[0].turns.push(turnOf('r2', '2026-06-03T10:00:00+09:00', '新しい案', 'tk1-new'))
    let release!: () => void
    mock.turnsGate = new Promise(resolve => { release = resolve })
    fireEvent.click(screen.getByRole('button', { name: '履歴を読取' }))
    await waitFor(() => expect(mock.turnsCalls).toEqual(['sk1-p', 'sk1-p']))
    await act(async () => { finish(); await Promise.resolve() })
    expect(await screen.findByText(/会話履歴を確かめています/)).toBeTruthy()
    expect(sentTexts()).toEqual([])
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('反映して')
    await act(async () => { release(); await Promise.resolve() })
    expect(await screen.findByText('新しい案')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '送信' }))
    await waitFor(() => expect(sentTexts()).toEqual(['反映して']))
    expect(sentRevisions()).toEqual(['tk1-new'])
  })

  it('AC-5: 削除の後に遅れて届いた本文で、消した会話は戻らない', async () => {
    mock.history.conversations.push(conversation('sk1-a', '会話A', '2026-06-02T10:00:00+09:00'), conversation('sk1-b', '会話B', '2026-06-03T10:00:00+09:00'))
    let release!: () => void
    mock.turnsGate = new Promise(resolve => { release = resolve })
    const user = userEvent.setup()
    mount()
    await user.click(await screen.findByRole('button', { name: '会話A' }))
    await openDelete(user, '会話A')
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '削除' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: '会話A' })).toBeNull())
    await act(async () => { release(); await Promise.resolve() })
    expect(screen.queryByRole('button', { name: '会話A' })).toBeNull()
    expect(screen.queryByText('会話Aの回答')).toBeNull()
    expect(screen.getByRole('button', { name: '会話B' })).toBeTruthy()
  })
})

// --- #189: タブを戻すたびに一覧を取り直さない ----------------------------------------
const show = (view: ReturnType<typeof mount>, avatarActive: boolean) =>
  view.rerender(<DobermanChatProvider><DobermanPane avatarActive={avatarActive} /></DobermanChatProvider>)
/** 別のタブへ移って戻る、を times 回。 */
const bounce = (view: ReturnType<typeof mount>, times = 1) => { for (let i = 0; i < times; i++) { show(view, false); show(view, true) } }
/** 次の一覧取得を止めておき、release で返させる。 */
const holdList = () => {
  let release = () => {}
  mock.listGate = new Promise<void>(resolve => { release = resolve })
  return () => act(async () => { release(); await new Promise(resolve => setTimeout(resolve, 0)) })
}
const flush = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
it('#189 AC-1・#221 AC-1: 最初の表示で 1 回だけ一覧を取り、タブを 3 往復しても取り直さない。空の一覧でも同じ。整備の件数は表示では数え直さない', async () => {
  for (const conversations of [[saved('sk1-a', '会話A')], []]) {
    cleanup(); mock.listCalls = 0; mock.statusCalls = 0
    mock.history = { conversations, invalid: [] }
    const view = mount()
    await waitFor(() => expect(mock.listCalls).toBe(1))
    await waitFor(() => expect(screen.queryByText('履歴を読み込み中…')).toBeNull())
    // 数えたのは案件に着いたときの 1 回だけ。最初の表示は数えない（#221）。
    await waitFor(() => expect(mock.statusCalls).toBe(1))
    for (let i = 1; i <= 3; i++) { bounce(view); await act(async () => {}) }
    await flush()
    expect(mock.statusCalls).toBe(1)
    expect(mock.listCalls).toBe(1)
    if (conversations.length) expect(screen.getByRole('button', { name: '会話A' })).toBeTruthy()
  }
})
it('#221 AC-2: 案件に着いたときの数え直しの途中にタブを 3 往復しても追加の実行は無く、途中経過と結果は反映される', async () => {
  let release = () => {}
  mock.sniffGate = new Promise<void>(resolve => { release = resolve })
  mock.status = WORK_INDEXED
  const view = mount()
  await waitFor(() => expect(mock.statusCalls).toBe(1))
  bounce(view, 3)
  await act(async () => {})
  expect(mock.statusCalls).toBe(1)
  await act(async () => release())
  expect(await screen.findByRole('listitem', { name: '作業' })).toBeTruthy()
  await flush()
  expect(mock.statusCalls).toBe(1)
})
it('#237: 取り直す操作を読み取りの途中に 3 回しても予約の取り直しは無く、最後の読み取りの結果だけを使う', async () => {
  mount()
  await waitFor(() => expect(mock.statusCalls).toBe(1))
  await flush()
  let release = () => {}
  mock.sniffGate = new Promise<void>(resolve => { release = resolve })
  const save = screen.getByRole('button', { name: '保存 0_KeyContext/charter.md' })
  // 1 回目の読み取りは止めたまま、古い字数を返す。後の 2 回が新しい字数を返す。
  mock.status = { unreviewed: [], key_context: { files: { 'charter.md': 100 }, total: 100, limit: 5000, over: false, unreadable: [] } }
  fireEvent.click(save)
  mock.status = { unreviewed: [], key_context: { files: { 'charter.md': 300 }, total: 300, limit: 5000, over: false, unreadable: [] } }
  fireEvent.click(save); fireEvent.click(save)
  await act(async () => {})
  expect(mock.statusCalls).toBe(4)
  expect(await screen.findByText('2 ファイルの合計 300 字（文字数上限 5,000 字）')).toBeTruthy()
  await act(async () => release())
  await flush()
  expect(mock.statusCalls).toBe(4)
  expect(screen.getByText('2 ファイルの合計 300 字（文字数上限 5,000 字）')).toBeTruthy()
  expect(screen.queryByText('2 ファイルの合計 100 字（文字数上限 5,000 字）')).toBeNull()
})
it('#221 AC-3: 数えた案件 A は保持した件数を出し、まだ数えていない案件 B には A の件数も未確認の 0 件も出さない', async () => {
  mock.status = WORK_INDEXED
  const view = mount()
  expect(await screen.findByRole('listitem', { name: '作業' })).toBeTruthy()
  await flush()
  const sniffs = mock.statusCalls
  // B に着いたが、B の判定はまだ終わっていない（数えていない）。
  focus.startProposal.mockImplementation(() => new Promise(() => {}))
  mock.project = '/project-b'; focus.projectPath = '/project-b'
  show(view, true)
  await flush()
  expect(mock.statusCalls).toBe(sniffs)
  expect(screen.queryByRole('listitem', { name: '作業' })).toBeNull()
  expect(screen.queryByText('未整備はありません')).toBeNull()
  // A へ戻ると、保持していた A の件数がすぐ出る（タブの表示では数え直さない）。
  mock.project = '/project'; focus.projectPath = '/project'
  show(view, true)
  expect(screen.getByRole('listitem', { name: '作業' })).toBeTruthy()
  await flush()
  expect(mock.statusCalls).toBe(sniffs)
})
it('#189 AC-2: 取得中にタブを往復しても同じ案件の取得を重ねず、A→B→A でも案件ごとに 1 回で、遅れた結果は混ざらない', async () => {
  const release = holdList()
  mock.history.conversations.push(saved('sk1-a', '会話A'))
  const view = mount()
  await waitFor(() => expect(mock.listCalls).toBe(1))
  bounce(view, 3)
  expect(mock.listCalls).toBe(1)
  // 案件 A の取得が遅れている間に B へ移り、B の一覧（空）を受け取ってから A へ戻る。
  mock.history = { conversations: [], invalid: [] }
  mock.project = '/project-b'
  show(view, true)
  await waitFor(() => expect(mock.listProjects).toEqual(['/project', '/project-b']))
  await waitFor(() => expect(screen.queryByText('履歴を読み込み中…')).toBeNull())
  expect(screen.queryByRole('button', { name: '会話A' })).toBeNull()
  mock.project = '/project'
  show(view, true)
  expect(screen.getByText('履歴を読み込み中…')).toBeTruthy()
  await release()
  expect(await screen.findByRole('button', { name: '会話A' })).toBeTruthy()
  mock.project = '/project-b'
  show(view, true)
  await waitFor(() => expect(screen.queryByRole('button', { name: '会話A' })).toBeNull())
  expect(mock.listProjects).toEqual(['/project', '/project-b'])
})
it('#189 AC-2: 再試行ボタンを続けて押しても、取得中は次の取得を起動しない', async () => {
  mock.listError = new Error('list failed')
  const user = userEvent.setup()
  mount()
  await screen.findByRole('alert')
  const release = holdList()
  const retry = within(screen.getByRole('alert')).getByRole('button', { name: '再試行' })
  await user.click(retry); await user.click(retry); await user.click(retry)
  expect(mock.listCalls).toBe(2)
  await release()
})
it('#189 AC-3: 初回の取得に失敗したら再試行で一覧を出し、以後のタブ切替では取り直さない。失敗だけの案件は次の表示で取り直す', async () => {
  mock.history.conversations.push(saved('sk1-a', '会話A'))
  mock.listError = new Error('list failed')
  const user = userEvent.setup()
  const view = mount()
  expect(within(await screen.findByRole('alert')).getByText(/list failed/)).toBeTruthy()
  // 失敗の反映そのものでは取り直さない。
  await flush()
  expect(mock.listCalls).toBe(1)
  // 失敗だけの案件は、次に表示したときに取り直す。
  mock.listError = new Error('list failed again')
  bounce(view)
  await waitFor(() => expect(mock.listCalls).toBe(2))
  expect(within(await screen.findByRole('alert')).getByText(/list failed again/)).toBeTruthy()
  await user.click(within(screen.getByRole('alert')).getByRole('button', { name: '再試行' }))
  expect(await screen.findByRole('button', { name: '会話A' })).toBeTruthy()
  expect(screen.queryByRole('alert')).toBeNull()
  bounce(view, 3)
  expect(mock.listCalls).toBe(3)
})
it('#189 AC-6: 一覧の取得後に始めて終えた会話を選ぶと一覧を 1 回取り直し、保存済みの本文が揃うまで送れない', async () => {
  const key = 'sk1-new'
  const user = userEvent.setup()
  const view = mount()
  await waitFor(() => expect(mock.listCalls).toBe(1))
  // 一覧を取った後で始めて終えた会話。一覧には行が無く、job からだけ出ている。
  const job = makeJob(key); job.title = '後から始めた会話'; job.connection = 'closed'; job.canSend = false
  job.turns = [{ turnKey: 'tk1-n', prompt: '質問N', text: '回答N', status: 'completed', startedAt: 1, receivedAt: 0, sent: true, stopRequested: false, result: { history_persisted: true } }]
  mock.jobs = [job]
  mock.history.conversations.push({ ...saved(key, '後から始めた会話'), backend: 'claude', turns: [{ run_id: 'tk1-n', at: '2026-12-13T00:00:00Z', prompt: '質問N', reply: '回答N' } as DobermanSavedTurn] })
  await screen.findByRole('button', { name: '後から始めた会話' })
  // 選ぶまでは取り直さない（タブ往復でも）。
  bounce(view)
  expect(mock.listCalls).toBe(1)
  const release = holdList()
  await user.click(screen.getByRole('button', { name: '後から始めた会話' }))
  await waitFor(() => expect(mock.listCalls).toBe(2))
  typeDraft('続きN')
  expect(sendButton().disabled).toBe(true)
  await release()
  await waitFor(() => expect(mock.turnsCalls).toContain(key))
  await waitFor(() => expect(sendButton().disabled).toBe(false))
  expect(starts()).toHaveLength(0)
  expect(screen.getAllByText('回答N')).toHaveLength(1)
  // 一覧に載った後は、選び直してもタブを往復しても取り直さない。
  bounce(view)
  await flush()
  expect(mock.listCalls).toBe(2)
})
it('#189 AC-6: 取り直しても一覧に載らない会話は、タブを戻すたびには取り直さない', async () => {
  const job = makeJob('sk1-ghost'); job.title = '載らない会話'; job.connection = 'closed'; job.canSend = false
  job.turns = [{ turnKey: 'tk1-g', prompt: '質問G', text: '回答G', status: 'completed', startedAt: 1, receivedAt: 0, sent: true, stopRequested: false, result: { history_persisted: true } }]
  mock.jobs = [job]
  const user = userEvent.setup()
  const view = mount()
  await user.click(await screen.findByRole('button', { name: '載らない会話' }))
  await waitFor(() => expect(mock.listCalls).toBe(2))
  await waitFor(() => expect(screen.queryByText('履歴を読み込み中…')).toBeNull())
  bounce(view, 3)
  await flush()
  expect(mock.listCalls).toBe(2)
})
