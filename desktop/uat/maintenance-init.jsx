// Doberman の「整備」欄（実 DobermanSniffSection）を、?project= の案件で描画する（#9）。provider は AppProviders から
// 整備欄が使うものだけを同じ順で置く。上にはドーベルマンのタブ（数字と説明、Issue #121）を、
// AiAgentPanel と同じ組み方（useDobermanTabNotice の件数と文言を、Tooltip > TabsTrigger asChild >
// TooltipTrigger の順で包む。Issue #124）で置く。件数の数え直しと
// 標準の整理ルールを置く操作は maintenance-init.config.mjs が実 CLI（fixture HOME）へ流す。
import React, { StrictMode, useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { DobermanChatProvider } from '../src/hooks/doberman-chat-provider'
import { ListenSessionProvider } from '../src/hooks/listen-session-provider'
import { MinutesJobProvider } from '../src/hooks/minutes-job-provider'
import { WorkspaceFocusProvider } from '../src/hooks/workspace-focus-provider'
import { useDobermanChat, useDobermanTabNotice } from '../src/hooks/useDobermanChat'
import { DobermanSniffSection } from '../src/components/ai-agent/doberman-sniff-section'
import { Badge } from '../src/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '../src/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipTrigger } from '../src/components/ui/tooltip'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
const project = params.get('project')
globalThis.isTauri = true
mockIPC(async () => null, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

function Page() {
  const { refreshMinutes } = useDobermanChat()
  const notice = useDobermanTabNotice(project)
  useEffect(() => refreshMinutes(project), [refreshMinutes])
  return (
    <main className="min-h-screen w-[420px] bg-background p-4 text-foreground" data-project={project}>
      <Tabs value="plan" className="mb-4">
        <TabsList className="w-full">
          <Tooltip>
            <TabsTrigger value="plan" className="text-xs" asChild>
              <TooltipTrigger>
                <span className="relative flex flex-col gap-0 leading-tight">
                  <span>文脈整備AI</span>
                  <span className="text-[10px] text-muted-foreground">ドーベルマン</span>
                  {notice.count > 0 && (
                    <Badge
                      aria-label={notice.label}
                      className="absolute top-1/2 left-full ml-1.5 h-4 min-w-4 -translate-y-1/2 px-1 text-[10px]"
                    >
                      {notice.count}
                    </Badge>
                  )}
                </span>
              </TooltipTrigger>
            </TabsTrigger>
            {notice.count > 0 && <TooltipContent side="bottom">{notice.label}</TooltipContent>}
          </Tooltip>
        </TabsList>
      </Tabs>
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
