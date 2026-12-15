import type { ReactNode } from "react"
import { ProjectsProvider } from "@/hooks/projects-provider"
import { SetupProvider } from "@/hooks/setup-provider"
import { ListenSessionProvider } from "@/hooks/listen-session-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { DobermanChatProvider } from "@/hooks/doberman-chat-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"
import { AgentRunsProvider } from "@/hooks/agent-runs-provider"
import { ProjectTypeProvider } from "@/hooks/project-type-provider"
import { PluginSuggestionsProvider } from "@/hooks/plugin-suggestions-provider"
import { ReactMentionsProvider } from "@/hooks/react-mentions-provider"

/**
 * Main renderer's process-lifetime state graph. App owns layout and display preferences.
 * Keep this component and its providers mounted across language, theme and project changes.
 * AgentRuns derives from the execution providers above it; never reorder it outside them.
 * PostMeetingExtras reads ListenSession and MinutesJob, so it sits below both (#2544).
 * WorkspaceFocus sits above DobermanChat, which starts the weekly tidy-up on reaching a project (#3489).
 * ReactMentions reads the registered projects, so it sits below ProjectsProvider (#177).
 * ProjectType/Suggestions are shared by dialogs and the central pane.
 * Settings owns its smaller graph in SettingsApp, without execution providers.
 */
export function AppProviders({ children }: { children: ReactNode }) {
  return (
    <ProjectsProvider syncRole="main">
      <SetupProvider>
        <ListenSessionProvider>
          <MinutesJobProvider>
            <PostMeetingExtrasProvider>
              <WorkspaceFocusProvider>
                <DobermanChatProvider>
                  <MinutesCorrectChatProvider>
                    <ReactMentionsProvider>
                      <AgentRunsProvider>
                        <PluginSuggestionsProvider>
                          <ProjectTypeProvider>{children}</ProjectTypeProvider>
                        </PluginSuggestionsProvider>
                      </AgentRunsProvider>
                    </ReactMentionsProvider>
                  </MinutesCorrectChatProvider>
                </DobermanChatProvider>
              </WorkspaceFocusProvider>
            </PostMeetingExtrasProvider>
          </MinutesJobProvider>
        </ListenSessionProvider>
      </SetupProvider>
    </ProjectsProvider>
  )
}
