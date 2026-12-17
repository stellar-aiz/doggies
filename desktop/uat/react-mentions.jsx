// 実 ShepherdPane と実 provider（ReactMentionsProvider を含む）を描画する。外部 I/O だけを専用 Vite config で置き換える（#177 第 4 段）。
// タブは AiAgentPanel と同じく、確認待ちのメンションの件数をシェパードのタブに出す。
import React, { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { applyLanguage, translate as uiT } from '../src/lib/i18n'
import { AgentTab } from '../src/components/ai-agent/agent-tab'
import { ShepherdPane } from '../src/components/ai-agent/shepherd-pane'
import { Tabs, TabsList } from '../src/components/ui/tabs'
import { TooltipProvider } from '../src/components/ui/tooltip'
import { ListenSessionProvider } from '../src/hooks/listen-session-provider'
import { MinutesJobProvider } from '../src/hooks/minutes-job-provider'
import { PostMeetingExtrasProvider } from '../src/hooks/post-meeting-extras-provider'
import { MinutesCorrectChatProvider } from '../src/hooks/minutes-correct-chat-provider'
import { PaneLayoutProvider } from '../src/hooks/pane-layout-provider'
import { ReactMentionsProvider } from '../src/hooks/react-mentions-provider'
import { useListenSession } from '../src/hooks/useListenSession'
import { useReactMentions } from '../src/hooks/useReactMentions'
import { needsUser } from '../src/lib/react-mentions'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
const scene = params.get('s') ?? 'standby'
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')
if (params.get('theme') === 'dark') document.documentElement.classList.add('dark')
document.head.insertAdjacentHTML('beforeend', '<style>*,*::before,*::after{animation:none!important;transition:none!important}</style>')
const PROJECT = '/tmp/react-mentions-uat/sample'
// 即時返答の場面は、端末に覚えたモードから描く（provider が読む localStorage）
if (scene === 'instant' || scene === 'instant-review') localStorage.setItem('doggies.react-mentions.instant', JSON.stringify([PROJECT]))
else localStorage.removeItem('doggies.react-mentions.instant')
localStorage.removeItem('doggies.react-mentions.stopped')
/** ボタンが出るまで待って押す。Radix の Tabs は mousedown で切り替わる。 */
const pressWhenReady = (find, press = (el) => el.click()) => {
  const timer = setInterval(() => { const el = find(); if (el) { clearInterval(timer); press(el) } }, 100)
  return () => clearInterval(timer)
}

function Header() {
  const todo = useReactMentions()?.projects[PROJECT]?.mentions.filter(needsUser).length ?? 0
  return (
    <div className="shrink-0 border-b border-border p-2">
      <Tabs value="meeting"><TabsList className="w-full">
        <AgentTab kind="meeting" notice={{ count: todo, label: uiT('確認待ちのメンション {{count}} 件', { count: todo }) }} />
        <AgentTab kind="work" />
        <AgentTab kind="plan" />
      </TabsList></Tabs>
    </div>
  )
}

/** 会議中の場面は、会議を始めた状態から描く。確認の場面は 1 行を押して開く。 */
function Scene() {
  const { start } = useListenSession()
  useEffect(() => {
    if (scene === 'instant-ask') {
      return pressWhenReady(() => [...document.querySelectorAll('[role="tab"]')].find((b) => b.textContent === uiT('すぐ返信する')),
        (el) => el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 })))
    }
    if (scene === 'instant-review') {
      return pressWhenReady(() => [...document.querySelectorAll('button')].find((b) => b.textContent?.includes('予算の上限はいくら？')))
    }
    if (scene === 'standby' || scene === 'instant') return
    start({ repoRoot: '.', projectDir: PROJECT, projectName: 'サンプル案件', language: 'ja' })
    if (scene !== 'review') return
    const timer = setInterval(() => {
      const line = [...document.querySelectorAll('button')].find((b) => b.textContent?.includes(uiT('確認待ちのメンション')))
      if (line) { clearInterval(timer); line.click() }
    }, 100)
    return () => clearInterval(timer)
  }, [start])
  return null
}

createRoot(document.getElementById('root')).render(
  <TooltipProvider>
    <PaneLayoutProvider>
      <ListenSessionProvider>
        <MinutesJobProvider>
          <PostMeetingExtrasProvider>
            <MinutesCorrectChatProvider>
              <ReactMentionsProvider>
                <div style={{ height: '100vh' }} className="flex flex-col bg-background text-foreground">
                  <Header />
                  <div className="relative flex min-h-0 flex-1"><ShepherdPane /></div>
                  <Scene />
                </div>
              </ReactMentionsProvider>
            </MinutesCorrectChatProvider>
          </PostMeetingExtrasProvider>
        </MinutesJobProvider>
      </ListenSessionProvider>
    </PaneLayoutProvider>
  </TooltipProvider>
)
