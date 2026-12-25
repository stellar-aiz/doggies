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
import { ProjectsContext } from '../src/hooks/useProjects'
import { AgentRunsProvider } from '../src/hooks/agent-runs-provider'
import { AgentRail } from '../src/components/agent-rail'
import { SidebarProvider } from '../src/components/ui/sidebar'
import { WorkspaceFocusProvider } from '../src/hooks/workspace-focus-provider'
import { useWorkspaceFocus } from '../src/hooks/useWorkspaceFocus'
import { fixtureProject } from '@/lib/shepherd'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')
if (params.get('theme') === 'dark') document.documentElement.classList.add('dark')
const post = params.get('scenario') === 'shepherd-post-meeting'
// 作業一覧の行から会議の詳細を開く（Issue #526）。本体のサイドバーと同じ遷移の要求を出す。
function Rail() {
  const { focus } = useWorkspaceFocus()
  return <AgentRail onSelect={(run) => void focus(run.projectPath, run.agent, run.target)} />
}
if (post && !fixtureProject) throw Error('provision desktop_home first')
createRoot(document.getElementById('root')).render(
  <ProjectsContext.Provider value={post ? { initialLoaded: true, projects: [fixtureProject] } : null}>
  <div style={{ height: '100vh' }} className="bg-background text-foreground">
    <PaneLayoutProvider>
      <ListenSessionProvider>
        <MinutesJobProvider>
          <PostMeetingExtrasProvider>
            <MinutesCorrectChatProvider>
              {post ? <WorkspaceFocusProvider><AgentRunsProvider>
                <div className="flex h-full">
                  <aside className="w-64 border-r p-3" data-project={fixtureProject.path}>
                    {fixtureProject.name}
                    <SidebarProvider className="min-h-0 flex-col"><Rail /></SidebarProvider>
                  </aside>
                  <main className="min-w-0 flex-1"><ShepherdPane /></main>
                </div>
              </AgentRunsProvider></WorkspaceFocusProvider> : <ShepherdPane />}
            </MinutesCorrectChatProvider>
          </PostMeetingExtrasProvider>
        </MinutesJobProvider>
      </ListenSessionProvider>
    </PaneLayoutProvider>
  </div>
  </ProjectsContext.Provider>
)
