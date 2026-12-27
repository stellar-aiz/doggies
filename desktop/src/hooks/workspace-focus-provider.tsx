import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { type WorkspaceAgentKind } from "@/components/ai-agent/agents"
import type { AgentRunTarget } from "@/hooks/useAgentRuns"
import { recordProjectOpen } from "@/lib/projects"
import { REPO_ROOT } from "@/lib/repoRoot"
import { appendAppLog } from "@/lib/app-log"
import {
  DEFAULT_AGENT,
  WorkspaceFocusContext,
  type FocusRequest,
  type WorkspaceFocusContextType,
} from "@/hooks/useWorkspaceFocus"

// 選択中プロジェクト + 選択中の犬タブを App 直下で保持する（#1395）。画面遷移
// （/projects ⇄ /settings）でも失われないので、#1191 の「切替でタブを維持する」意図が
// プロジェクト切替だけでなく画面遷移でも守られる。
export function WorkspaceFocusProvider({ children }: { children: ReactNode }) {
  const [projectPath, setProjectPath] = useState<string | null>(null)
  const [agent, setAgent] = useState<WorkspaceAgentKind>(DEFAULT_AGENT)
  // Selection stays in each dog pane. This provider transports one-shot intent only.
  const [focusRequest, setFocusRequest] = useState<FocusRequest | null>(null)
  const nonce = useRef(0)
  const leaveGuard = useRef<(() => Promise<boolean>) | null>(null)
  const resolving = useRef(false)
  const pending = useRef<{
    projectPath: string; agent: WorkspaceAgentKind; target?: AgentRunTarget
    resolve: (accepted: boolean) => void
  } | null>(null)

  // 実際に切り替わった案件だけを数える。未選択、離脱拒否、同じ案件での犬の切り替えは含めない。
  useEffect(() => {
    if (projectPath) void recordProjectOpen(REPO_ROOT, projectPath)
      .catch(() => appendAppLog("[workspace-focus] project usage failed").catch(() => {}))
  }, [projectPath])

  const selectProject = useCallback((next: string) => setProjectPath(next), [])

  const registerLeaveGuard = useCallback((guard: () => Promise<boolean>) => {
    leaveGuard.current = guard
    return () => { if (leaveGuard.current === guard) leaveGuard.current = null }
  }, [])

  const focus = useCallback((nextPath: string, nextAgent: WorkspaceAgentKind, target?: AgentRunTarget) => new Promise<boolean>((resolve) => {
    // One pending destination: a newer click replaces the older destination while the
    // current dialog asks whether its draft can be closed.
    pending.current?.resolve(false)
    pending.current = { projectPath: nextPath, agent: nextAgent, target, resolve }
    if (resolving.current) return
    resolving.current = true
    void (async () => {
      let allowed = false
      try { allowed = await (leaveGuard.current?.() ?? true) }
      catch {
        // A failed editor guard must leave the current workspace and draft intact.
        try { void appendAppLog("[workspace-focus] leave guard failed").catch(() => {}) }
        catch { /* Logging cannot interrupt navigation cleanup. */ }
      }
      finally {
        const next = pending.current
        pending.current = null
        resolving.current = false
        if (allowed && next) {
          setProjectPath(next.projectPath)
          setAgent(next.agent)
          if (next.target) setFocusRequest({
            projectPath: next.projectPath,
            agent: next.agent,
            target: next.target,
            nonce: ++nonce.current,
          })
        }
        next?.resolve(allowed)
      }
    })()
  }), [])

  const value = useMemo<WorkspaceFocusContextType>(
    () => ({ projectPath, agent, focusRequest, selectProject, setAgent, focus, registerLeaveGuard }),
    [projectPath, agent, focusRequest, selectProject, focus, registerLeaveGuard]
  )

  return <WorkspaceFocusContext.Provider value={value}>{children}</WorkspaceFocusContext.Provider>
}
