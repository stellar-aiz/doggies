import { minimumCenterWidth } from "@/lib/pane-layout"
import { usePaneLayout } from "@/hooks/pane-layout-provider"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { createContext, memo, useCallback, useContext, useMemo, useState } from "react"
import type { WorkspaceAgentKind } from "@/components/ai-agent/agents"
import { SidebarProvider, SidebarInset, SidebarTrigger, useSidebar } from "@/components/ui/sidebar"
import { AppSidebar as ProjectSidebar } from "@/components/app-sidebar"
import { ProjectMissingNotice } from "@/components/project-missing-notice"
import { ProjectTree as ProjectFiles } from "@/components/project-tree"
import { BugReportDialog } from "@/components/bug-report-dialog"
import { RosterImportDialog } from "@/components/roster-import-dialog"
import { Button } from "@/components/ui/button"
import { Users } from "lucide-react"
import { Separator } from "@/components/ui/separator"
import { useProjects } from "@/hooks/useProjects"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import type { AgentRunTarget } from "@/hooks/useAgentRuns"
import { cn } from "@/lib/utils"
import { type ProjectEntry } from "@/lib/projects"

// 犬タブの変更だけでは左右の案件一覧・ファイルツリーを描き直さない。
const AppSidebar = memo(ProjectSidebar)
const ProjectTree = memo(ProjectFiles)

// 選択中プロジェクトを 左ペイン（選択）→ 中央 AI / 右ツリー で共有する。
// #950: name だけでなく絶対 path も保持する（doggies 実行の project_dir として渡すため、
// AC-4）。都度 orgRoot + name を結合するのではなく選択時点で解決した path を持つ。
const ActiveProjectContext = createContext<ProjectEntry | null>(null)
// eslint-disable-next-line react-refresh/only-export-components
export function useActiveProject() {
  return useContext(ActiveProjectContext)
}

// 右ツリーで選択したパス（ローカル絶対パス）を 右ツリー → 中央 AI で共有する。
// activeProject と同型の共有状態。中央コンポーザが添付チップとして読む。
// openTree は閉じている右ツリーを開く（中央のスキルランチャーが「フォルダのデータを使う」
// 選択時にツリーへ誘導するために使う。#1024）。refreshTree は右ツリーを読み直させる
// （ファイルを動かす操作の後に、手動の「更新」やフォーカスを待たずに反映する。#3258）。
// refreshSignal はその合図の世代で、右ツリーのほかシェパードの議事録一覧も読み直しに使う（#3636）。
type SelectedPaths = {
  paths: string[]
  toggle: (path: string) => void
  clear: () => void
  openTree: () => void
  refreshTree: () => void
  refreshSignal?: number
}
const SelectedPathsContext = createContext<SelectedPaths>({
  paths: [],
  toggle: () => {},
  clear: () => {},
  openTree: () => {},
  refreshTree: () => {},
})
// eslint-disable-next-line react-refresh/only-export-components
export function useSelectedPaths() {
  return useContext(SelectedPathsContext)
}

type LayoutProps = {
  children: React.ReactNode
  title?: string
  headerActions?: React.ReactNode
}

// デスクトップ幅では閉じた案件一覧の帯が開き直す入口なので、ヘッダーの入口はモバイル幅だけに出す（Issue #354）。
export function CollapsedSidebarTrigger() {
  const { sidebarVisible, isMobile } = useSidebar()
  if (sidebarVisible || !isMobile) return null
  return (
    <>
      <SidebarTrigger className="-ml-1" />
      <Separator orientation="vertical" className="mr-2 h-4" />
    </>
  )
}

export function Layout({ children, title, headerActions }: LayoutProps) {
  useUiTranslation()
  // 左ペインで選択中のプロジェクト。中央 AI・右ツリーが参照する。選択そのものは
  // WorkspaceFocusProvider（#1395）が犬タブと一緒に保持し、ここは path から
  // ProjectEntry を解決するだけ。
  const { projectPath, selectProject: focusProject, focus } = useWorkspaceFocus()
  // プロジェクトを削除（#1215 の設定画面）すると projects が更新されるが、projectPath は
  // 削除済みのパスを指したまま残りうる。現在の一覧から同 path の最新エントリを引き直す
  // （含まれなければ null に落ちる）ことで、消えたプロジェクトを中央 AI・右ツリー・ヘッダーの
  // どこも参照しなくなり、name / favorite / missing（#1315）の更新も選択中プロジェクトに
  // 追随する。effect ではなく描画時の純粋導出にして
  // react-hooks/set-state-in-effect（このコードベースが一貫して避けている）を踏まない。
  const { projects } = useProjects()
  const activeProject = projectPath ? (projects.find((p) => p.path === projectPath) ?? null) : null
  // 右のプロジェクトツリーは開閉できる。閉じるとその場所に残る帯から再度開ける（Issue #354）。
  const paneLayout = usePaneLayout()
  const { setOpen: setPaneOpen } = paneLayout
  const setTreeOpen = useCallback((value: boolean) => setPaneOpen("project-tree", value), [setPaneOpen])
  // 右ツリーで選択中のパス。中央コンポーザの添付チップとして共有する。
  const [selectedPaths, setSelectedPaths] = useState<string[]>([])
  const toggleSelectedPath = useCallback((path: string) => {
    setSelectedPaths((prev) => (prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path]))
  }, [])
  const clearSelectedPaths = useCallback(() => setSelectedPaths([]), [])
  const openTree = useCallback(() => setTreeOpen(true), [setTreeOpen])
  const closeTree = useCallback(() => setTreeOpen(false), [setTreeOpen])
  // 右ツリーの読み直しの合図（#3258）。値を上げると ProjectTree が表示を消さずに読み直す。
  const [treeRefresh, setTreeRefresh] = useState(0)
  const refreshTree = useCallback(() => setTreeRefresh((n) => n + 1), [])
  // プロジェクト選択のハンドラ。別プロジェクトに変わった時だけ、旧プロジェクトの添付選択
  // （絶対パス）を持ち越さないようクリアする。effect ではなくイベントハンドラで行うことで
  // react-hooks/set-state-in-effect を避けつつ、切替に確実に追随する。
  // agent 指定つきの呼び出し（左ペインの Agent 一覧、#1395）は犬タブも同時に切り替える。
  // target つきなら当該作業先を開く要求も併せて出す（#1400, #2820）。
  const selectProject = useCallback(
    async (nextPath: string, agent?: WorkspaceAgentKind, target?: AgentRunTarget) => {
      if (agent && !await focus(nextPath, agent, target)) return false
      if (!agent) focusProject(nextPath)
      if (projectPath !== nextPath) setSelectedPaths([])
      return true
    },
    [projectPath, focus, focusProject]
  )
  const selectedPathsValue = useMemo<SelectedPaths>(
    () => ({ paths: selectedPaths, toggle: toggleSelectedPath, clear: clearSelectedPaths, openTree, refreshTree, refreshSignal: treeRefresh }),
    [selectedPaths, toggleSelectedPath, clearSelectedPaths, openTree, refreshTree, treeRefresh]
  )

  return (
    <ActiveProjectContext.Provider value={activeProject}>
     <SelectedPathsContext.Provider value={selectedPathsValue}>
      <SidebarProvider className="min-h-0 flex-1 overflow-hidden">
        <AppSidebar activeProject={activeProject} onSelectProject={selectProject} />
        <SidebarInset className="min-h-0 flex flex-col" style={{ minWidth: minimumCenterWidth(paneLayout.visible, paneLayout.strip) }}>
          <header className="flex h-14 shrink-0 items-center gap-2 border-b border-sidebar-border bg-sidebar px-4 text-sidebar-foreground">
            <CollapsedSidebarTrigger />
            {title && (
              <h1 className="font-semibold">
                {title}
                {activeProject && (
                  <span className="ml-1 font-normal text-muted-foreground">/ {activeProject.name}</span>
                )}
              </h1>
            )}
            <div className="ml-auto flex items-center gap-2">
              {/* 選択中の案件へ名簿を取り込む入口（#3467 → #3621）。名簿の入口はここ 1 つ（名簿は同期フォルダに
                  あり、doggies は編集しない）。フォルダが見つからない案件では出さない。 */}
              {activeProject && !activeProject.missing && (
                <RosterImportDialog key={activeProject.path} projectDir={activeProject.path} projectName={activeProject.name}>
                  <Button variant="outline" size="sm" className="shrink-0" title={uiT("チームの名簿を、この案件へ取り込みます")}>
                    <Users />{uiT("名簿を取り込む")}
                  </Button>
                </RosterImportDialog>
              )}
              {activeProject && (
                <BugReportDialog key={`report-${activeProject.path}`} project={activeProject} />
              )}
              {headerActions}
              {/* プロジェクト設定（#1343）は中央ヘッダーに置かず、左ペインの案件行メニューから開く（#3392）。 */}
            </div>
          </header>
          <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            {/* missing（フォルダのリネーム / 移動でレジストリが stale・#1315）のプロジェクトを
                選択中は、中央コンテンツの代わりに復旧案内を出す（存在しないパスへの読み取りが
                「履歴なし」として無言で空描画されるのを防ぐ）。relink 成功時は選択を新パスへ
                差し替え、上の純粋導出が更新後のエントリを引き直す。
                children（中央 AI ペイン）は差し替えではなく非表示にする: unmount すると
                別プロジェクトで走っている実行中ターンの state と稼働表示まで失われる（#1395）。 */}
            {activeProject?.missing && (
              <ProjectMissingNotice project={activeProject} onRelinked={focusProject} />
            )}
            <div className={cn("flex min-h-0 flex-1 flex-col", activeProject?.missing && "hidden")}>{children}</div>
          </main>
        </SidebarInset>
        {/* 右ペイン: プロジェクトツリー。SidebarInset の外でフルハイト配置する。閉じている間はツリーの中身を
            描かず（読み直しもしない）、開き直す帯だけを残す。決めるのは PaneFrame（Issue #354） */}
        {/* missing のプロジェクトはツリーに渡さない（存在しないパスの list-tree は空を返し、
            「空のプロジェクト」に見えてしまうため未選択と同じ表示に倒す・#1315） */}
        <ProjectTree project={activeProject?.missing ? null : activeProject} refreshSignal={treeRefresh} onClose={closeTree} />
      </SidebarProvider>
     </SelectedPathsContext.Provider>
    </ActiveProjectContext.Provider>
  )
}
