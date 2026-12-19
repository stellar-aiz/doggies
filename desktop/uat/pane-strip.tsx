/* eslint-disable react-refresh/only-export-components -- Standalone UAT entry point. */
// 閉じたペインの場所に残る帯（Issue #354）を、本番の部品（PaneFrame / PaneToggle / Sidebar / ChatList）で確かめる検証用ページ。
// LLM も案件の読み書きも使わない。会話一覧・議事録一覧の出し分けは本番と同じく usePaneAvailability で宣言し、
// 閉じたら中身を描かずに空の PaneFrame（帯）だけを残す形も本番の呼び出し側と同じにしている。
//
// 起動: npm run dev -- --port <endpoints.desktop_dev の port>
// 画面: /uat/pane-strip.html?tab=husky|doberman|shepherd|meeting&theme=light|dark&lang=ja|en
//   tab=husky / doberman: 会話一覧のあるタブ。shepherd: 議事録・記録一覧のある待機画面。meeting: どちらも無い会議中の画面。
// ページ下の「記録」欄に、帯や開閉ボタンが残した pane_layout の記録（applog と同じ値）を出す。
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import '../src/globals.css'
import { applyLanguage } from '../src/lib/i18n'
import { WindowFrame } from '../src/components/ui/window-frame'
import { PaneFrame, PaneViewport, PaneToggle } from '../src/components/ui/pane'
import { SidebarProvider, Sidebar, SidebarHeader, SidebarContent, SidebarInset, SidebarTrigger, useSidebar } from '../src/components/ui/sidebar'
import { PaneLayoutProvider, usePaneAvailability, usePaneLayout } from '../src/hooks/pane-layout-provider'
import { minimumCenterWidth } from '../src/lib/pane-layout'
import { ChatList, ChatRow } from '../src/components/ai-agent/chat-list'

const params = new URLSearchParams(location.search)
const initialTab = ['husky', 'doberman', 'shepherd', 'meeting'].includes(params.get('tab') ?? '') ? params.get('tab')! : 'husky'
if (params.get('theme') === 'dark') document.documentElement.classList.add('dark')
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')
// recordAppDiagnostic は Tauri の append_app_log に届く。その引数をページの「記録」欄へ写す。
const records: string[] = []
const listeners = new Set<() => void>()
globalThis.isTauri = true
mockIPC(async (cmd, args) => {
  const message = cmd === 'app_log_write' ? String((args as { message?: unknown }).message ?? '') : ''
  if (message.includes('"pane_layout"') && /"pane_action":"(open|close|toggle)"/.test(message)) {
    records.push(message.replace(/^desktop_lifecycle /, ''))
    listeners.forEach(fn => fn())
  }
  return null
}, { shouldMockEvents: true })

const rows = (label: string) => Array.from({ length: 30 }, (_, i) => <p key={i} className="px-2 py-1 text-sm">{label} {i + 1}</p>)
const TABS = [['husky', '作業支援AI'], ['doberman', '文脈整備AI'], ['shepherd', '情報収集AI（待機）'], ['meeting', '情報収集AI（会議中）']] as const

// 本番の layout.tsx と同じく、ヘッダーの案件一覧の入口はモバイル幅で閉じているときだけ出す。
function CollapsedSidebarTrigger() {
  const { sidebarVisible, isMobile } = useSidebar()
  return !sidebarVisible && isMobile ? <SidebarTrigger /> : null
}

function Records() {
  const [, setTick] = useState(0)
  useEffect(() => { const fn = () => setTick(n => n + 1); listeners.add(fn); return () => { listeners.delete(fn) } }, [])
  return <pre data-testid="records" className="max-h-24 shrink-0 overflow-auto border-t p-2 text-xs">{records.slice(-6).join('\n') || '（記録なし）'}</pre>
}

function Workspace() {
  const layout = usePaneLayout()
  const [tab, setTab] = useState(initialTab)
  const sessionTab = tab === 'husky' || tab === 'doberman'
  usePaneAvailability('session-list', sessionTab)
  usePaneAvailability('minutes-list', tab === 'shepherd')
  return <SidebarProvider className="min-h-0 flex-1 overflow-hidden">
    <Sidebar>
      <SidebarHeader className="flex-row items-center">プロジェクト<SidebarTrigger className="ml-auto" /></SidebarHeader>
      <SidebarContent>{rows('案件')}</SidebarContent>
    </Sidebar>
    <SidebarInset className="min-h-0 flex flex-col" style={{ minWidth: minimumCenterWidth(layout.visible, layout.strip) }}>
      <header data-testid="main-header" className="flex h-14 shrink-0 items-center gap-2 border-b border-sidebar-border bg-sidebar px-4">
        <CollapsedSidebarTrigger />
        <h1 className="font-semibold">プロジェクト / empty-chat-a</h1>
      </header>
      <div className="flex shrink-0 gap-2 border-b px-4 py-2">
        {TABS.map(([id, label]) => <button key={id} data-tab={id} aria-pressed={tab === id} className={tab === id ? 'font-semibold underline' : ''} onClick={() => setTab(id)}>{label}</button>)}
      </div>
      <div className="flex min-h-0 flex-1">
        {sessionTab && (layout.opened['session-list']
          ? <ChatList createLabel="新しい会話" onCreate={() => {}} toggleTitle="会話一覧を閉じる">
              {Array.from({ length: 8 }, (_, i) => <ChatRow key={i} title={`会話 ${i + 1}`} selected={i === 0} running={false} onSelect={() => {}} />)}
            </ChatList>
          : <PaneFrame paneId="session-list" />)}
        {tab === 'shepherd' && (layout.opened['minutes-list']
          ? <PaneFrame paneId="minutes-list" className="border-r border-border">
              <div className="flex items-center gap-1 p-2"><span className="flex-1 text-xs">議事録</span><PaneToggle paneId="minutes-list" className="h-8 w-8 shrink-0" title="議事録リストを折りたたむ" /></div>
              <PaneViewport as="nav" paneId="minutes-list" className="px-2 pb-2">{rows('議事録')}</PaneViewport>
            </PaneFrame>
          : <PaneFrame paneId="minutes-list" />)}
        <div className="min-w-0 flex-1 p-4 text-sm">中央（{TABS.find(([id]) => id === tab)![1]}）</div>
      </div>
      <Records />
    </SidebarInset>
    {layout.opened['project-tree']
      ? <PaneFrame paneId="project-tree" className="border-l border-sidebar-border bg-sidebar">
          <div className="flex h-14 shrink-0 items-center justify-between border-b border-sidebar-border px-4"><span className="font-semibold">empty-chat-a</span><PaneToggle paneId="project-tree" className="h-8 w-8" title="ツリーを閉じる" /></div>
          <PaneViewport paneId="project-tree" className="p-2">{rows('ファイル')}</PaneViewport>
        </PaneFrame>
      : <PaneFrame paneId="project-tree" />}
  </SidebarProvider>
}

createRoot(document.getElementById('root')!).render(<PaneLayoutProvider><WindowFrame><Workspace /></WindowFrame></PaneLayoutProvider>)
