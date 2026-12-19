/* eslint-disable react-refresh/only-export-components -- Standalone UAT entry point. */
// Named, no-LLM fixture. Uses production display owners and chat following, not copied CSS.
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import '../src/globals.css'
import { WindowFrame } from '../src/components/ui/window-frame'
import { PaneFrame, PaneViewport, PaneToggle, ScrollViewport } from '../src/components/ui/pane'
import { SidebarProvider, Sidebar, SidebarHeader, SidebarContent, SidebarFooter, SidebarInset } from '../src/components/ui/sidebar'
import { PaneLayoutProvider, usePaneAvailability, usePaneLayout } from '../src/hooks/pane-layout-provider'
import { minimumCenterWidth } from '../src/lib/pane-layout'
import { useChatSurface } from '../src/hooks/use-chat-surface'
import { Dialog, DialogContent, DialogTitle, DialogTrigger } from '../src/components/ui/dialog'
import { AlertDialog, AlertDialogContent, AlertDialogTitle, AlertDialogDescription, AlertDialogTrigger, AlertDialogAction } from '../src/components/ui/alert-dialog'

const rows = Array.from({ length: 60 }, (_, i) => <p key={i} className="p-2">{i + 1}: 検証用の長い名前の資料・議事録・プロジェクト</p>)

function Chat() {
  const [turns, setTurns] = useState(1)
  const [lines, setLines] = useState(1)
  const { scrollRef, anchorRef, turnRef, turnMinHeight, beginTurn } = useChatSurface({ anchor: 'turn-start', conversationKey: 'fixture' })
  return <>
    <div className="shrink-0 flex gap-3 p-2">
      <button onClick={() => { setTurns(n => n + 1); setLines(1); beginTurn() }}>新しいターン</button>
      <button onClick={() => setLines(n => n + 20)}>返答を追加</button>
    </div>
    <ScrollViewport ref={scrollRef} data-testid="chat-scroll" className="p-4">
      {Array.from({ length: turns - 1 }, (_, i) => <div key={i} className="h-96 border-b">過去の会話 {i + 1}</div>)}
      <div ref={turnRef} style={{ minHeight: turnMinHeight }}>
        <p ref={anchorRef}>最新ターン {turns}</p>
        {Array.from({ length: lines }, (_, i) => <p key={i} className="p-2">返答 {i + 1}</p>)}
      </div>
    </ScrollViewport>
    <textarea aria-label="未送信入力" className="shrink-0 border p-2" placeholder="切替後も維持する入力" />
  </>
}

function Workspace() {
  const layout = usePaneLayout()
  const [mode, setMode] = useState('本文')
  const rail = new URLSearchParams(location.search).get('rail') === 'session-list' ? 'session-list' : 'minutes-list'
  usePaneAvailability('minutes-list', rail === 'minutes-list')
  usePaneAvailability('session-list', rail === 'session-list')
  return <SidebarProvider className="flex-1">
    <Sidebar>
      <SidebarHeader><PaneToggle paneId="project-navigation" title="左を閉じる" />プロジェクト</SidebarHeader>
      <SidebarContent>{rows}</SidebarContent>
      <SidebarFooter>左フッター</SidebarFooter>
    </Sidebar>
    <SidebarInset className="min-h-0" style={{ minWidth: minimumCenterWidth(layout.visible, layout.strip) }}>
      <header className="flex shrink-0 items-center gap-3 border-b p-2">
        <PaneToggle paneId="project-navigation" title="左の開閉" />
        {['本文', '会話'].map(label => <button key={label} onClick={() => setMode(label)}>{label}</button>)}
        <PaneToggle paneId={rail} /><PaneToggle paneId="project-tree" />
        <Dialog><DialogTrigger>長文モーダル</DialogTrigger><DialogContent><DialogTitle>検証用</DialogTitle>{rows}</DialogContent></Dialog>
        <AlertDialog><AlertDialogTrigger>長文確認</AlertDialogTrigger><AlertDialogContent><AlertDialogTitle>確認の検証</AlertDialogTitle><AlertDialogDescription>検証専用。外部作用はありません。</AlertDialogDescription>{rows}<AlertDialogAction>確認して閉じる</AlertDialogAction></AlertDialogContent></AlertDialog>
      </header>
      <div className="flex min-h-0 flex-1">
        <PaneFrame paneId={rail} className="border-r">
          <header className="shrink-0 p-2">{rail === 'minutes-list' ? '議事録一覧' : 'セッション一覧'}</header><PaneViewport paneId={rail}>{rows}</PaneViewport>
        </PaneFrame>
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <ScrollViewport data-testid="body-scroll" className={mode === '本文' ? 'p-4' : 'hidden'}>{rows}</ScrollViewport>
          <div className={`min-h-0 flex-1 flex-col ${mode === '会話' ? 'flex' : 'hidden'}`}><Chat /></div>
        </div>
      </div>
    </SidebarInset>
    <PaneFrame paneId="project-tree" className="border-l"><header className="shrink-0 p-2">ファイル一覧</header><PaneViewport paneId="project-tree">{rows}</PaneViewport></PaneFrame>
  </SidebarProvider>
}

function Fixture() {
  const [error, setError] = useState(false)
  const [settings, setSettings] = useState(false)
  return <WindowFrame header={<>
    <div className="app-titlebar h-8 shrink-0 bg-[#0E2A3A] text-white">doggies 開発版 — 検証用</div>
    <div className="flex gap-4 p-2"><button onClick={() => setError(v => !v)}>長いエラー</button><button onClick={() => setSettings(v => !v)}>設定表示</button></div>
    {error && <ScrollViewport role="alert" className="max-h-24 flex-none">{rows}</ScrollViewport>}
  </>}>
    <div className={`min-h-0 min-w-0 flex-1 flex-col ${settings ? 'hidden' : 'flex'}`}><Workspace /></div>
    {settings && <ScrollViewport data-testid="settings-scroll">{rows}</ScrollViewport>}
  </WindowFrame>
}
createRoot(document.getElementById('root')!).render(<PaneLayoutProvider><Fixture /></PaneLayoutProvider>)
