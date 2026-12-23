// 左下「作業」（実 AgentRail）のプロジェクト別の開閉と件数を確かめる検証用ページ（Issue #153）。
// 実行状態は provider ではなくこのページが持つ（fixture: agent_runs_multi_project）。Husky・自動整備を
// 本当に走らせずに、複数案件の混在・終了・確認済みを再現するため。行の並びは provider と同じ
// （稼働中を開始の古い順 → 終了を新しい順）。プロジェクトは fixture HOME の empty-chat-a / -b を使う。
//
// 起動: npm run dev -- --port <endpoints.desktop_dev の port>
// 画面: /uat/agent-rail.html?home=<fixtures.desktop_home.path の実パス（macOS は /private/tmp/…）>&scenario=multi|interleaved|long|slot|auto-tidy&lang=ja|en&width=<ペイン幅 px>
//
// Issue #171: scenario=long は A/B それぞれに長い日本語の主表示を持つ実行中・終了行を置き、字下げと文字サイズの
// 変更前後を同じ幅（width、既定 256 = 初期幅。最小は 160）で比べるために使う。
//
// Issue #197: scenario=slot は A/B それぞれに長い主表示で補足（開始時刻など）のある行と、題名も開始時刻も無く
// 補足の出ない行を、稼働中・終了の両方で置く。「A の Husky を終了させる」で A の長い稼働中の行（a1）を終了させ、
// 行末の点が同じ位置の「×」に替わることを同じ幅で比べる。
//
// Issue #500: scenario=auto-tidy は A に通常作業と自動整備、B に自動整備だけを置き、「自動整備」の見出しだけが
// 閉じて始まることを確かめる。ほかの scenario の autoPatrol は automatic を持たない手動の整備。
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
const home = params.get('home') || '/tmp/doggies-uat/home'
const scenario = params.get('scenario') || 'multi'
const width = Number(params.get('width')) || 256
globalThis.isTauri = true
mockIPC(async () => null, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

const A = { projectPath: `${home}/projects/20260101_empty-chat-a`, projectName: 'empty-chat-a' }
const B = { projectPath: `${home}/projects/20260101_empty-chat-b`, projectName: 'empty-chat-b' }
const T0 = new Date().setHours(9, 0, 0, 0)
const min = (n) => T0 + n * 60_000
const husky = (p, chat, detail, n) => ({ ...p, id: `${p.projectPath}::work::${chat}`, agent: 'work', target: { kind: 'thread', chatId: chat }, detail, startedAt: min(n) })
const autoPatrol = (p, n) => ({ ...p, id: `${p.projectPath}::plan::auto-patrol`, agent: 'plan', target: { kind: 'home' }, activity: 'tidying-all', startedAt: min(n) })

const running = (run) => ({ ...run, status: 'running' })
const finished = (run, finishedAt) => ({ ...run, status: 'finished', finishedAt })
const LONG = 'あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん'
const bare = (p, chat) => ({ ...p, id: `${p.projectPath}::work::${chat}`, agent: 'work', target: { kind: 'thread', chatId: chat }, startedAt: 0 })
const initial = scenario === 'slot' ? [
  running(husky(A, 'a1', `A実行中：${LONG}`, 0)),
  running(bare(A, 'a2')),
  running(husky(B, 'b1', `B実行中：${LONG}`, 1)),
  running(bare(B, 'b2')),
  finished(husky(A, 'a0', `A終了済：${LONG}`, -30), min(-5)),
  finished(bare(A, 'a9'), 0),
  finished(husky(B, 'b0', `B終了済：${LONG}`, -20), min(-3)),
  finished(bare(B, 'b9'), 0),
] : scenario === 'long' ? [
  running(husky(A, 'a1', `A実行中：${LONG}`, 0)),
  running(husky(B, 'b1', `B実行中：${LONG}`, 1)),
  finished(husky(A, 'a0', `A終了済：${LONG}`, -30), min(-5)),
  finished(husky(B, 'b0', `B終了済：${LONG}`, -20), min(-3)),
] : scenario === 'auto-tidy' ? [
  running(husky(A, 'a1', 'A: 競合3社の粗利比較', 0)),
  running({ ...autoPatrol(A, 1), automatic: true }),
  running({ ...autoPatrol(B, 2), automatic: true }),
] : [
  running(husky(A, 'a1', 'A: 競合3社の粗利比較', 0)),
  running(husky(B, 'b1', 'B: 提案書の骨子', 1)),
  running(autoPatrol(A, 2)),
  ...(scenario === 'interleaved'
    ? [running(husky(B, 'b2', 'B: 議事録の要点整理', 3))]
    : [finished(husky(A, 'a0', 'A: 市場規模の試算', -30), min(-5))]),
]

function Page() {
  const [runs, setRuns] = useState(initial)
  const [selected, setSelected] = useState(null)
  const value = useMemo(() => ({
    runs,
    publish() {},
    retract() {},
    dismiss: (id) => setRuns((rs) => rs.filter((r) => r.id !== id || r.status !== 'finished')),
  }), [runs])
  // provider と同じく、終了した行は稼働中の後ろ・終了の先頭（新しい順）へ移る。
  const finish = (id) => setRuns((rs) => {
    const run = rs.find((r) => r.id === id && r.status === 'running')
    if (!run) return rs
    const rest = rs.filter((r) => r !== run)
    const firstFinished = rest.findIndex((r) => r.status === 'finished')
    const at = firstFinished < 0 ? rest.length : firstFinished
    return [...rest.slice(0, at), finished(run, Date.now()), ...rest.slice(at)]
  })
  return (
    <AgentRunsContext.Provider value={value}>
      <div className="flex h-screen bg-background text-foreground">
        <div className="flex flex-col justify-end border-r bg-sidebar" style={{ width, flexShrink: 0 }} data-testid="rail">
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
