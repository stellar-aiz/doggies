// Doberman の「整備」欄（実 DobermanSniffSection）を、?project= の案件で描画する（#9）。provider は AppProviders から
// 整備欄が使うものだけを同じ順で置く。件数の数え直しと
// 標準の整理ルールを置く操作は maintenance-init.config.mjs が実 CLI（fixture HOME）へ流す。
import React, { StrictMode, useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { DobermanChatProvider } from '../src/hooks/doberman-chat-provider'
import { ListenSessionProvider } from '../src/hooks/listen-session-provider'
import { MinutesJobProvider } from '../src/hooks/minutes-job-provider'
import { WorkspaceFocusProvider } from '../src/hooks/workspace-focus-provider'
import { useDobermanChat } from '../src/hooks/useDobermanChat'
import { DobermanSniffSection } from '../src/components/ai-agent/doberman-sniff-section'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
const project = params.get('project')
globalThis.isTauri = true
mockIPC(async () => null, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

function Page() {
  const { refreshMinutes } = useDobermanChat()
  useEffect(() => refreshMinutes(project), [refreshMinutes])
  return (
    <main className="min-h-screen w-[420px] bg-background p-4 text-foreground" data-project={project}>
      <DobermanSniffSection projectDir={project} />
    </main>
  )
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ListenSessionProvider>
      <MinutesJobProvider>
        <WorkspaceFocusProvider>
          <DobermanChatProvider><Page /></DobermanChatProvider>
        </WorkspaceFocusProvider>
      </MinutesJobProvider>
    </ListenSessionProvider>
  </StrictMode>
)
