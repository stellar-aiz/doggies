// 左下「作業」（実 AgentRail）のプロジェクト別の開閉と件数を確かめる検証用ページ（Issue #153）。
// 実行状態は provider ではなくこのページが持つ（fixture: agent_runs_multi_project）。Husky・自動整備を
// 本当に走らせずに、複数案件の混在・終了・確認済みを再現するため。行の並びは provider と同じ
// （稼働中を開始の古い順 → 終了を新しい順）。プロジェクトは fixture HOME の empty-chat-a / -b を使う。
//
// 起動: npm run dev -- --port <endpoints.desktop_dev の port>
// 画面: /uat/agent-rail.html?home=<fixtures.desktop_home.path>&scenario=multi|interleaved&lang=ja|en
import React, { StrictMode, useMemo, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { AgentRunsContext } from '../src/hooks/useAgentRuns'
import { PaneLayoutProvider } from '../src/hooks/pane-layout-provider'
import { SidebarProvider } from '../src/components/ui/sidebar'
import { AgentRail } from '../src/components/agent-rail'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
const home = (params.get('home') || '/tmp/doggies-uat/home').replace(/^\/tmp\//, '/private/tmp/')
const scenario = params.get('scenario') || 'multi'
globalThis.isTauri = true
mockIPC(async () => null, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

const A = { projectPath: `${home}/projects/20260101_empty-chat-a`, projectName: 'empty-chat-a' }
const B = { projectPath: `${home}/projects/20260101_empty-chat-b`, projectName: 'empty-chat-b' }
const T0 = new Date().setHours(9, 0, 0, 0)
const min = (n) => T0 + n * 60_000
const husky = (p, chat, detail, n) => ({ ...p, id: `${p.projectPath}::work::${chat}`, agent: 'work', target: { kind: 'thread', chatId: chat }, detail, startedAt: min(n) })
const autoPatrol = (p, n) => ({ ...p, id: `${p.projectPath}::plan::auto-patrol`, agent: 'plan', target: { kind: 'home' }, activity: 'tidying-all', startedAt: min(n) })

const initial = scenario === 'interleaved'
  ? {
      running: [husky(A, 'a1', 'A: 競合3社の粗利比較', 0), husky(B, 'b1', 'B: 提案書の骨子', 1), autoPatrol(A, 2), husky(B, 'b2', 'B: 議事録の要点整理', 3)],
      finished: [],
    }
  : {
      running: [husky(A, 'a1', 'A: 競合3社の粗利比較', 0), husky(B, 'b1', 'B: 提案書の骨子', 1), autoPatrol(A, 2)],
      finished: [{ ...husky(A, 'a0', 'A: 市場規模の試算', -30), finishedAt: min(-5) }],
    }

function Page() {
  const [state, setState] = useState(initial)
  const [selected, setSelected] = useState(null)
  const runs = useMemo(() => [
    ...state.running.map((r) => ({ ...r, status: 'running' })),
    ...state.finished.map((r) => ({ ...r, status: 'finished' })),
  ], [state])
  const value = useMemo(() => ({
    runs,
    publish() {},
    retract() {},
    dismiss: (id) => setState((s) => ({ ...s, finished: s.finished.filter((r) => r.id !== id) })),
  }), [runs])
  const finish = (id) => setState((s) => {
    const run = s.running.find((r) => r.id === id)
    if (!run) return s
    return { running: s.running.filter((r) => r.id !== id), finished: [{ ...run, finishedAt: Date.now() }, ...s.finished] }
  })
  return (
    <AgentRunsContext.Provider value={value}>
      <div className="flex h-screen bg-background text-foreground">
        <div className="flex flex-col justify-end border-r bg-sidebar" style={{ width: 256, flexShrink: 0 }} data-testid="rail">
          <AgentRail onSelect={(run) => setSelected(run)} />
        </div>
        <aside className="space-y-3 p-4 text-sm">
          <p className="font-medium">fixture: agent_runs_multi_project（scenario={scenario}）</p>
          <p>A = {A.projectName}（{A.projectPath}）<br />B = {B.projectName}（{B.projectPath}）</p>
          <button type="button" className="rounded border px-2 py-1" onClick={() => finish(`${A.projectPath}::work::a1`)}>A の Husky を終了させる</button>
          <p data-testid="selected">選択: {selected ? `${selected.projectName} / ${selected.agent} / ${JSON.stringify(selected.target)}` : 'なし'}</p>
        </aside>
      </div>
    </AgentRunsContext.Provider>
  )
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <PaneLayoutProvider>
      <SidebarProvider><Page /></SidebarProvider>
    </PaneLayoutProvider>
  </StrictMode>
)
