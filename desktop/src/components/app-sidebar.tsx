import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, uiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useMemo, useState, type ReactNode } from "react"
import { useLocation, useNavigate } from "react-router-dom"
import {
  AlertTriangle,
  Folder,
  FolderInput,
  Loader2,
  MoreHorizontal,
  Plus,
  Settings,
  Star,
  Trash2,
} from "lucide-react"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInput,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { AgentRail } from "@/components/agent-rail"
import { CreateProjectDialog } from "@/components/create-project-dialog"
import { ImportProjectDialog } from "@/components/import-project-dialog"
import { ProjectSettingsDialog } from "@/components/project-settings-dialog"
import { RemoveProjectDialog } from "@/components/remove-project-dialog"
import { RunningDot } from "@/components/running-dot"
import type { WorkspaceAgentKind } from "@/components/ai-agent/agents"
import { useProjects } from "@/hooks/useProjects"
import { useListenSession } from "@/hooks/useListenSession"
import type { AgentRun, AgentRunTarget } from "@/hooks/useAgentRuns"
import { useNotificationActivation } from "@/hooks/useCompletionNotifications"
import { appendAppLog } from "@/lib/app-log"
import type { ProjectEntry } from "@/lib/projects"
import { openSettingsWindow } from "@/lib/settings-window"
import { listen, type UnlistenFn } from "@tauri-apps/api/event"
import { resolveLlmBackend } from "@/lib/llm-backend"
import { REPO_ROOT } from "@/lib/repoRoot"
import type { SecretCapability } from "@/lib/secrets"

function ProjectProvider({ projectDir }: { projectDir: string }) {
  const [backend, setBackend] = useState<SecretCapability | null>(null)

  useEffect(() => {
    let disposed = false
    let request = 0
    let unlisten: UnlistenFn | undefined
    const refresh = () => {
      const current = ++request
      void resolveLlmBackend(REPO_ROOT, projectDir).then((value) => {
        if (!disposed && current === request) setBackend(value)
      }).catch((error: unknown) => {
        if (disposed || current !== request) return
        setBackend(null)
        const detail = error instanceof Error ? error.message : String(error)
        void appendAppLog(`[sidebar-provider] resolution failed: ${detail}`).catch(() => {})
      })
    }
    void listen("llm-backend-changed", refresh).then((stop) => {
      if (disposed) stop()
      else { unlisten = stop; refresh() }
    }).catch((error: unknown) => {
      const detail = error instanceof Error ? error.message : String(error)
      void appendAppLog(`[sidebar-provider] listener registration failed: ${detail}`).catch(() => {})
      if (!disposed) refresh()
    })
    return () => { disposed = true; unlisten?.() }
  }, [projectDir])

  return backend && <span className="ml-auto pr-2 text-xs text-muted-foreground">{backend === "claude" ? "Claude" : "Codex"}</span>
}

// お気に入りグループのラベル（先頭固定・#1239）。groupKey は "_" で分割するが、この
// ラベルは接頭辞グループとは別枠なので固定文字列で衝突しない。
const FAVORITES_GROUP = "お気に入り"

// グループキー = 最初の "_" より前。"_" が無い / 先頭が "_" のものは名前そのもの。
function groupKey(name: string): string {
  const idx = name.indexOf("_")
  return idx > 0 ? name.slice(0, idx) : name
}

// お気に入り（#1239）を最上部の 1 グループにまとめ、残りを従来どおり接頭辞でグループ化する。
// お気に入りに入れたプロジェクトは接頭辞グループには重複表示しない（上へ「移動」する）。
function groupProjects(entries: ProjectEntry[]): [string, ProjectEntry[]][] {
  const byName = (a: ProjectEntry, b: ProjectEntry) => a.name.localeCompare(b.name)
  const favorites = entries.filter((e) => e.favorite).sort(byName)

  const groups = new Map<string, ProjectEntry[]>()
  for (const entry of entries) {
    if (entry.favorite) continue
    const key = groupKey(entry.name)
    const group = groups.get(key) ?? []
    group.push(entry)
    groups.set(key, group)
  }
  const rest = [...groups.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, items]): [string, ProjectEntry[]] => [key, [...items].sort(byName)])

  return favorites.length ? [[FAVORITES_GROUP, favorites], ...rest] : rest
}

// 起動時に選択するプロジェクト: 一覧最上部（= groupProjects の表示順の先頭）。お気に入りは
// 先頭グループなので従来どおり優先され、無ければアーカイブ（"_" 始まり）以外の先頭になる（#1239）。
// 表示順から導出するのは、以前のフォールバックがレジストリの**登録順**の先頭を返しており、
// お気に入りが 1 件も無い環境では「一覧最上部」という説明と一致していなかったため（#1398）。
function initialSelection(projects: ProjectEntry[]): ProjectEntry | undefined {
  const candidates = projects.filter((p) => p.favorite || !p.name.startsWith("_"))
  return groupProjects(candidates)[0]?.[1][0]
}

type ProjectMenuKind = "dropdown" | "context"

function ProjectMenuActions({ Item, onSettings, onRemove }: {
  Item: typeof DropdownMenuItem | typeof ContextMenuItem
  onSettings: () => void
  onRemove: () => void
}) {
  useUiTranslation()
  return (
    <>
      <Item onSelect={onSettings}><Settings />{uiT("プロジェクト設定")}</Item>
      <Item variant="destructive" onSelect={onRemove}><Trash2 />{uiT("削除")}</Item>
    </>
  )
}

// 行の右クリックと overflow（#1446）は同じ操作・ダイアログ state を使う。Portal は両 Trigger の
// 外に置き、ダイアログは両 Content の外で保持する（RemoveProjectDialog の冒頭コメント参照）。
// プロジェクト設定（#1343）はこの行の案件を対象に開き、選択中の案件は動かさない（#3392）。
function ProjectRowMenu({ project, openMenu, onOpenChange, children }: {
  project: ProjectEntry
  openMenu: ProjectMenuKind | null
  onOpenChange: (kind: ProjectMenuKind, open: boolean) => void
  children: ReactNode
}) {
  useUiTranslation()
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const requestRemove = () => setConfirmOpen(true)
  const requestSettings = () => setSettingsOpen(true)

  return (
    <>
      <ContextMenu open={openMenu === "context"} onOpenChange={(open) => onOpenChange("context", open)}>
        <DropdownMenu open={openMenu === "dropdown"} onOpenChange={(open) => onOpenChange("dropdown", open)}>
          <ContextMenuTrigger asChild onContextMenu={(event) => event.stopPropagation()}>
            <SidebarMenuItem>
              {children}
              <DropdownMenuTrigger asChild>
                {/* showOnHover でも展開中は data-[state=open] で表示が維持される（ui/sidebar.tsx） */}
                <SidebarMenuAction showOnHover title={uiT("その他の操作")} aria-label={uiT("{{value0}} の操作", { value0: project.name })}>
                  <MoreHorizontal />
                </SidebarMenuAction>
              </DropdownMenuTrigger>
            </SidebarMenuItem>
          </ContextMenuTrigger>
          <DropdownMenuContent side="right" align="start">
            <ProjectMenuActions Item={DropdownMenuItem} onSettings={requestSettings} onRemove={requestRemove} />
          </DropdownMenuContent>
        </DropdownMenu>
        <ContextMenuContent>
          <ProjectMenuActions Item={ContextMenuItem} onSettings={requestSettings} onRemove={requestRemove} />
        </ContextMenuContent>
      </ContextMenu>
      <RemoveProjectDialog project={project} open={confirmOpen} onOpenChange={setConfirmOpen} />
      <ProjectSettingsDialog open={settingsOpen} onOpenChange={setSettingsOpen} projectDir={project.path}
        orgId={project.org_id} orgName={project.org_name ?? null} />
    </>
  )
}

export function AppSidebar({
  activeProject,
  onSelectProject,
}: {
  activeProject: ProjectEntry | null
  /**
   * agent つきで呼ぶと、プロジェクト選択と中央ペインの犬タブを同時に切り替える（#1395）。
   * target つきなら、その犬の当該作業まで開く。
   * 受け取るのは ProjectEntry ではなく path。登録した直後でまだ projects に載っていない
   * プロジェクトも選べるようにするため（#1398）。
   */
  onSelectProject: (projectPath: string, agent?: WorkspaceAgentKind, target?: AgentRunTarget) => Promise<boolean>
}) {
  useUiTranslation()
  const location = useLocation()
  const { sidebarVisible } = useSidebar()
  const navigate = useNavigate()
  const { projects, isLoading, error, setFavorite } = useProjects()
  // シェパードが聞き取り中（live）／議事録生成中（post）のプロジェクトにインジケータを出す
  // （#1212 / #1274）。生成中は projectDir 集合で持ち、行ごとに O(1) で引く。
  const { liveSession, generatingSessions } = useListenSession()
  const generatingDirs = useMemo(
    () => new Set(generatingSessions.map((s) => s.projectDir)),
    [generatingSessions]
  )
  const [query, setQuery] = useState("")
  const [openProjectMenu, setOpenProjectMenu] = useState<{
    path: string; group: string; kind: ProjectMenuKind
  } | null>(null)
  // ★トグルの失敗文言（#1967）。provider は共有 error に載せず throw するので、押した場所の
  // 近く（一覧の直上）に出す。次の操作・再読込で消える。
  const [favoriteError, setFavoriteError] = useState<UiMessage | string | null>(null)
  const [settingsError, setSettingsError] = useState<UiMessage | string | null>(null)

  const toggleFavorite = async (path: string, favorite: boolean) => {
    setFavoriteError(null)
    try {
      await setFavorite(path, favorite)
    } catch (e) {
      setFavoriteError(errorUiMessage(e))
    }
  }

  const openSettings = async () => {
    setSettingsError(null)
    try {
      await openSettingsWindow()
    } catch (openError) {
      setSettingsError(uiMessage("設定ウィンドウを開けませんでした。もう一度お試しください。"))
      const detail = openError instanceof Error ? openError.message : String(openError)
      const message = `[settings-window] open failed: ${detail}`
      console.error(message)
      try {
        await appendAppLog(message)
      } catch (logError) {
        console.error("[settings-window] failed to append app log", logError)
      }
    }
  }

  useEffect(() => {
    // 初期選択（#1239）は**まだ選択が無いときだけ**適用する。projects 依存のまま無条件に
    // 呼ぶと、レジストリを書き換える操作（★トグル・インポート・削除・relink）のたびに
    // 選択が一覧の先頭へ戻っていた（#1398）。
    // activeProject は Layout が projects からの純粋導出で渡すので、選択中プロジェクトが
    // 一覧から消えた場合も null に落ち、この同じ経路で選び直される。
    if (activeProject) return
    const first = initialSelection(projects)
    if (first) onSelectProject(first.path)
  }, [projects, activeProject, onSelectProject])

  // Agent 一覧からの遷移（#1395）: 該当プロジェクトを選び直しつつ犬タブも合わせ、run が
  // 作業先を持つ行なら当該スレッドや議事録会話まで開く（#1400, #2820）。レジストリから消えたプロジェクトの
  // run（削除直後等）は遷移先が無いので無視する（終了行の消去は行末の「終了」ボタンが担うので、
  // 遷移できなくても消せる。#1634）。作業終了の通知のクリックも同じ遷移を通る（#2605）。
  const selectRun = async (run: AgentRun) => {
    const entry = projects.find((p) => p.path === run.projectPath)
    if (!entry) {
      // 遷移を見送ったことを残す（#3126 はパスの表記ずれで黙って止まっていた）。
      void appendAppLog(`[agent-rail] run project not registered agent=${run.agent} project=${run.projectPath}`).catch(() => {})
      return false
    }
    if (!await onSelectProject(entry.path, run.agent, run.target)) return "cancelled" as const
    if (location.pathname !== "/projects") navigate("/projects")
    return true
  }
  useNotificationActivation(selectRun)

  // 検索: 名前の部分一致で絞り込んでからグループ化する。projects/query が実際に
  // 変わらない限り（isLoading 等の無関係な再レンダリングでは）再計算しない。
  const keyword = query.trim().toLowerCase()
  const groups = useMemo(() => {
    const filtered = projects.filter((entry) =>
      keyword ? entry.name.toLowerCase().includes(keyword) : true
    )
    return groupProjects(filtered)
  }, [projects, keyword])

  // 検索・読込・削除・折りたたみで行が消えた後に、古いメニューを再表示しない。
  // グループ移動でも Trigger は remount されるため、移動前の pointer anchor を復元しない。
  if (openProjectMenu !== null && (isLoading || error || !sidebarVisible ||
      !groups.some(([key, items]) => key === openProjectMenu.group &&
        items.some((entry) => entry.path === openProjectMenu.path)))) {
    setOpenProjectMenu(null)
  }

  return (
    <Sidebar>
      <SidebarHeader className="h-14 shrink-0 border-b border-sidebar-border p-0">
        <div className="flex h-full items-center gap-2 px-4">
          <img
            src="/avatars/doggies_logo.png"
            alt="doggies"
            className="h-8 w-8 shrink-0 rounded-lg object-contain"
          />
          <span className="text-base font-semibold leading-tight">doggies</span>
          {sidebarVisible && <SidebarTrigger className="ml-auto -mr-1" />}
        </div>
      </SidebarHeader>

      <SidebarContent>
        {/* メニュー: 新規作成 / インポート への導線（#1215: ページ遷移ではなく登録ダイアログを開く）。
            対の操作なので同じ行に並べる（#1740）。 */}
        <SidebarGroup>
          <SidebarGroupContent>
            {/* 登録が済んだら、その場でそのプロジェクトへ選択を移す（#1398）。ここは
                ワークスペースの導線なので「追加したものを開く」が期待動作になる。
                SettingsPage の同じダイアログは管理操作なので選択を動かさない。 */}
            <SidebarMenu className="flex-row">
              <SidebarMenuItem className="min-w-0 flex-1">
                <CreateProjectDialog onRegistered={onSelectProject}>
                  <SidebarMenuButton>
                    <Plus />
                    <span>{uiT("新規作成")}</span>
                  </SidebarMenuButton>
                </CreateProjectDialog>
              </SidebarMenuItem>
              <SidebarMenuItem className="min-w-0 flex-1">
                <ImportProjectDialog onRegistered={onSelectProject}>
                  <SidebarMenuButton>
                    <FolderInput />
                    <span>{uiT("インポート")}</span>
                  </SidebarMenuButton>
                </ImportProjectDialog>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        {/* プロジェクト一覧（接頭辞でグループ化） */}
        <SidebarGroup>
          <SidebarGroupLabel>{uiT("プロジェクト")}</SidebarGroupLabel>
          <SidebarGroupContent>
            <div className="px-2 pb-2">
              <SidebarInput
                placeholder={uiT("プロジェクトを検索")}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
          </SidebarGroupContent>
        </SidebarGroup>

        {favoriteError && (
          <SidebarGroup>
            <SidebarGroupContent>
              <p className="px-2 text-sm text-destructive">
                {uiT("お気に入りを変更できませんでした:") + " "}{renderUiMessage(favoriteError)}
              </p>
            </SidebarGroupContent>
          </SidebarGroup>
        )}

        {/* 状態分岐は project-tree.tsx と同じ順: ロード中 → エラー → 0件 → 検索不一致 → 一覧 */}
        {isLoading ? (
          <SidebarGroup>
            <SidebarGroupContent>
              <div className="flex items-center gap-2 px-2 py-2 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" />
                {uiT("読み込み中…")}</div>
            </SidebarGroupContent>
          </SidebarGroup>
        ) : error ? (
          <SidebarGroup>
            <SidebarGroupContent>
              <p className="px-2 py-2 text-sm text-destructive">
                {uiT("プロジェクトを読み込めませんでした:") + " "}{renderUiMessage(error)}
              </p>
            </SidebarGroupContent>
          </SidebarGroup>
        ) : projects.length === 0 ? (
          <SidebarGroup>
            <SidebarGroupContent>
              <p className="px-2 py-2 text-sm text-muted-foreground">
                {uiT("プロジェクトがありません。上の「新規作成」または「インポート」から追加できます。")}</p>
            </SidebarGroupContent>
          </SidebarGroup>
        ) : groups.length === 0 ? (
          <SidebarGroup>
            <SidebarGroupContent>
              <p className="px-2 py-2 text-sm text-muted-foreground">
                『{query.trim()}{uiT("』に一致するプロジェクトはありません。")}</p>
            </SidebarGroupContent>
          </SidebarGroup>
        ) : (
          groups.map(([key, items]) => (
            <SidebarGroup key={key}>
              <SidebarGroupLabel>
                {items[0]?.favorite ? uiT(FAVORITES_GROUP) : key} ({items.length})
              </SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {items.map((entry) => (
                    <ProjectRowMenu key={entry.path} project={entry}
                      openMenu={openProjectMenu?.path === entry.path && openProjectMenu.group === key ? openProjectMenu.kind : null}
                      onOpenChange={(kind, open) => {
                        // 別行・別入口を開いた後の古い close 通知で、新しいメニューを閉じない。
                        setOpenProjectMenu((current) => open ? { path: entry.path, group: key, kind }
                          : current?.path === entry.path && current.group === key && current.kind === kind ? null : current)
                      }}>
                      <SidebarMenuButton
                        size="sm"
                        isActive={activeProject?.path === entry.path}
                        onClick={() => {
                          onSelectProject(entry.path)
                          if (location.pathname !== "/projects") navigate("/projects")
                        }}
                        tooltip={entry.name}
                      >
                        <Folder className={entry.missing ? "opacity-50" : undefined} />
                        <span className={entry.missing ? "truncate text-muted-foreground" : "truncate"}>
                          {entry.name}
                        </span>
                        {/* missing（フォルダのリネーム / 移動で path が失われた stale エントリ・#1315）は
                            警告バッジを出す。存在しない path で live session / 生成中にはなり得ないので
                            既存 trailing バッジ群より優先してよい。 */}
                        {entry.missing ? (
                          <span
                            className="mr-12 ml-auto shrink-0 text-amber-500"
                            title={uiT("フォルダが見つかりません（選択すると復旧手順を表示）")}
                            aria-label={uiT("フォルダが見つかりません")}
                          >
                            <AlertTriangle className="size-3" />
                          </span>
                        ) : liveSession?.projectDir === entry.path ? (
                          <RunningDot
                            className="mr-12 ml-auto"
                            title={uiT("このプロジェクトで会議を聞き取り中")}
                            label={uiT("聞き取り中")}
                          />
                        ) : (
                          generatingDirs.has(entry.path) && (
                            <span
                              className="mr-12 ml-auto shrink-0 text-muted-foreground"
                              title={uiT("このプロジェクトで議事録を生成中")}
                              aria-label={uiT("議事録を生成中")}
                            >
                              <Loader2 className="size-3 animate-spin" />
                            </span>
                          )
                        )}
                      </SidebarMenuButton>
                      {/* お気に入りトグル（#1239）。お気に入りは常時 filled 表示、非お気に入りは
                          hover で outline を出す。行選択とは独立した sibling ボタンなので
                          クリックが行選択へ伝播しない。
                          既定の right-1 は「…」メニュー（#1446）に譲り、その内側に並べる。 */}
                      <SidebarMenuAction
                        className="right-7"
                        showOnHover={!entry.favorite}
                        onClick={() => void toggleFavorite(entry.path, !entry.favorite)}
                        title={entry.favorite ? uiT("お気に入りから外す") : uiT("お気に入りに追加")}
                        aria-label={entry.favorite ? uiT("お気に入りから外す") : uiT("お気に入りに追加")}
                      >
                        <Star className={entry.favorite ? "fill-current text-amber-500" : ""} />
                      </SidebarMenuAction>
                    </ProjectRowMenu>
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          ))
        )}
      </SidebarContent>

      {/* 稼働中のエージェント一覧（#1395）。SidebarContent の外に置き、プロジェクト一覧を
          スクロールしても常に見える位置に固定する。 */}
      <AgentRail onSelect={selectRun} />

      <SidebarFooter className="border-t border-sidebar-border">
        {settingsError && <p role="alert" className="px-2 text-sm text-destructive">{renderUiMessage(settingsError)}</p>}
        <SidebarMenu>
          <SidebarMenuItem className="flex items-center">
            <SidebarMenuButton className="size-8 shrink-0 justify-center" title={uiT("設定")} aria-label={uiT("設定")} onClick={() => void openSettings()}>
              <Settings />
            </SidebarMenuButton>
            {activeProject && !activeProject.missing && <ProjectProvider key={activeProject.path} projectDir={activeProject.path} />}
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>
  )
}
