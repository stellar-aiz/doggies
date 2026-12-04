// 実 ShepherdPane と実 provider を描画する。外部 I/O だけを専用 Vite config で置き換える（#2586）。
import React from 'react'
import { createRoot } from 'react-dom/client'
import { applyLanguage } from '../src/lib/i18n'
import { ShepherdPane } from '../src/components/ai-agent/shepherd-pane'
import { ListenSessionProvider } from '../src/hooks/listen-session-provider'
import { MinutesJobProvider } from '../src/hooks/minutes-job-provider'
import { PostMeetingExtrasProvider } from '../src/hooks/post-meeting-extras-provider'
import { MinutesCorrectChatProvider } from '../src/hooks/minutes-correct-chat-provider'
import { PaneLayoutProvider } from '../src/hooks/pane-layout-provider'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')
if (params.get('theme') === 'dark') document.documentElement.classList.add('dark')
createRoot(document.getElementById('root')).render(
  <div style={{ height: '100vh' }} className="bg-background text-foreground">
    <PaneLayoutProvider>
      <ListenSessionProvider>
        <MinutesJobProvider>
          <PostMeetingExtrasProvider>
            <MinutesCorrectChatProvider>
              <ShepherdPane />
            </MinutesCorrectChatProvider>
          </PostMeetingExtrasProvider>
        </MinutesJobProvider>
      </ListenSessionProvider>
    </PaneLayoutProvider>
  </div>
)
