import { PaneFrame, PaneToggle, PaneViewport } from "@/components/ui/pane"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react"
import {
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  ExternalLink,
  File,
  Folder,
  FolderOpen,
  Loader2,
  Paperclip,
  RefreshCw,
} from "lucide-react"
import { getCurrentWindow } from "@tauri-apps/api/window"
import { Button } from "@/components/ui/button"
import { SidebarInput } from "@/components/ui/sidebar"
import { useSelectedPaths } from "@/components/layout"
import {
  DirListError,
  listProjectDir,
  listTree,
  recordTreeTiming,
  type DirEntry,
  type DirListFailureKind,
  type TreeNode,
} from "@/lib/tree"
import { openFolderContents } from "@/lib/reveal"
import { FilePreviewDialog } from "@/components/file-preview-dialog"
import { openWithDefaultApp } from "@/lib/file-preview"
import { fileKindOf } from "@/lib/project-paths"
import { REPO_ROOT } from "@/lib/repoRoot"
import type { ProjectEntry } from "@/lib/projects"
import { cn } from "@/lib/utils"
import { TREE_GUIDE_CLASS } from "@/components/tree-guide"

// 読み込みがこの秒数を超えたら「時間がかかっています」と経過時間に切り替える（#1656 AC-1）。
// 読み込み自体は打ち切らない（OneDrive の未取得フォルダの列挙は正当に遅い）。
export const SLOW_LOADING_SECONDS = 15

// ツリーは横スクロールのため min-w-max の中に置かれる。お知らせは幅を 0 にして最長行の計算に加わらず、
// 最小幅で広がる。最小幅は親の幅と、見えている幅（ペインの @container の 100cqw から、その階層の
// 字下げを引いた幅）の小さい方にする。長い名前でツリーがペインより広くても、横に送らずに文と再試行が
// 見える（max-width は min-width に負けるので使わない）。改行の無い stderr も wrap-anywhere で折る（#1656）。
const NOTICE_CLASS = "flex w-0 gap-2"
type NoticeProps = { className?: string; depth?: number }
const noticeWidth = (depth = 0) => ({ minWidth: `min(100%, calc(100cqw - ${depth * TREE_INDENT_PX}px))` })

/** 読み込み中の表示。15 秒を超えたら経過時間と考えられる理由を出す。 */
function LoadingNotice({ className, depth }: NoticeProps) {
  useUiTranslation()
  // マウントからの経過秒。開始時刻を描画中に読まず、1 秒ごとに数える。
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const id = setInterval(() => setSeconds((n) => n + 1), 1000)
    return () => clearInterval(id)
  }, [])
  const slow = seconds >= SLOW_LOADING_SECONDS
  return (
    <div role="status" className={cn(NOTICE_CLASS, "items-center text-muted-foreground", className)} style={noticeWidth(depth)}>
      <Loader2 className="size-4 shrink-0 animate-spin" />
      <span className="min-w-0 wrap-anywhere">
        {slow
          ? uiT("読み込みに時間がかかっています（{{seconds}} 秒経過）。OneDrive などの同期中は時間がかかることがあります。", { seconds })
          : uiT("読み込み中…")}
      </span>
    </div>
  )
}

/**
 * 開いたフォルダが空だったときの表示。何も描かないと、一瞬の「読み込み中…」だけが見えて
 * 「開こうとして元に戻った」ように見えるため、取得が終わって空だったことを示す（#1656 の「空・取得中・失敗を区別」）。
 * 0 件の枝は個別の取得（list_project_dir）の結果だけなので（seedFromFull は 0 件の枝を埋めない）、空と言い切れる。
 */
function EmptyNotice({ className, depth }: NoticeProps) {
  useUiTranslation()
  return (
    <div role="status" className={cn(NOTICE_CLASS, "items-center text-muted-foreground", className)} style={noticeWidth(depth)}>
      <span className="min-w-0 wrap-anywhere">{uiT("空のフォルダです")}</span>
    </div>
  )
}

function FailureNotice({ message, onRetry, className, depth }: NoticeProps & { message: string; onRetry: () => void }) {
  useUiTranslation()
  return (
    <div className={cn(NOTICE_CLASS, "flex-wrap items-center text-destructive", className)} style={noticeWidth(depth)}>
      <span className="min-w-0 wrap-anywhere">{uiT("フォルダを読み込めませんでした:") + " "}{message}</span>
      <Button variant="outline" size="sm" className="h-6 shrink-0 px-2 text-xs" onClick={onRetry}>
        {uiT("再試行")}
      </Button>
    </div>
  )
}

// 枝ごとの取得結果（#1656）。gen は要求を出した時点の読み直し世代で、世代が古い枝は表示したまま
// 次に見えたとき（表示中なら今、閉じていれば次に開いたとき）に取り直す。取得中は「結果が無い・
// または世代が古い」状態として描画時に導出する（effect 本体で同期 setState を呼ばない）。
type DirResult =
  | { status: "ready"; gen: number; entries: DirEntry[] }
  | { status: "error"; gen: number; kind: DirListFailureKind; message: string }

// 検索と「すべて開く」に使う全体の列挙（doggies list-tree）。
type FullResult = { gen: number; status: "ready"; tree: TreeNode[] } | { gen: number; status: "error"; message: string }

// 枝は相対パスで引く。フォルダ名は `constructor` や `__proto__` でもよいので、素のオブジェクトではなく
// Map に持つ。session は案件を選ぶたびに増える番号で、選び直す前の結果を今の表示に混ぜない。
type Dirs = ReadonlyMap<string, DirResult>
type TreeState = { session: number; dirs: Dirs; full: FullResult | null }

type TreeContextValue = {
  projectDir: string
  dirs: Dirs
  isOpen: (rel: string) => boolean
  toggle: (rel: string) => void
  retry: (rel: string) => void
}

const TreeContext = createContext<TreeContextValue | null>(null)

function childRel(parent: string, name: string): string {
  return parent ? `${parent}/${name}` : name
}

function countNodes(nodes: TreeNode[]): number {
  return nodes.reduce((n, node) => n + 1 + countNodes(node.children ?? []), 0)
}

// list-tree の深さ上限（list_tree.py の _MAX_DEPTH）。これより深いフォルダの children は
// 「打ち切り」で空になっているので、遅延表示の結果として流用しない。議事録の下は上限が無い。
const FULL_TREE_MAX_DEPTH = 6
const MINUTES_REL = "1_Communication/Minutes"

/** 全体の列挙から、正確に読めているフォルダの直下と、すべてのフォルダの相対パスを取り出す。 */
function seedFromFull(tree: TreeNode[], gen: number) {
  const dirs = new Map<string, DirResult>()
  const folders: string[] = []
  const walk = (nodes: TreeNode[], rel: string, depth: number) => {
    const exact = depth <= FULL_TREE_MAX_DEPTH || rel === MINUTES_REL || rel.startsWith(`${MINUTES_REL}/`)
    // 全体の列挙は、読めなかったフォルダや議事録の下のリンク（中を辿らない）も子 0 件で返すので、
    // 0 件は「空」と言い切れない。ルート以外の 0 件の枝は埋めず、開いたときの個別の取得に任せる。
    // 個別の取得は画面を止めずに裏で走り、空・失敗・中身のどれかを出す。先に個別で取ってあった
    // 結果も、この 0 件で上書きされない。
    const ambiguousEmpty = rel !== "" && nodes.length === 0
    if (exact && !ambiguousEmpty) dirs.set(rel, { status: "ready", gen, entries: nodes.map(({ name, type }) => ({ name, type })) })
    for (const node of nodes) {
      if (node.type !== "folder") continue
      const path = childRel(rel, node.name)
      folders.push(path)
      if (exact) walk(node.children ?? [], path, depth + 1)
    }
  }
  walk(tree, "", 0)
  return { dirs, folders }
}

/** 1 行分の見た目と操作（添付・プレビュー・Finder/Explorer で開く）。フォルダの中身は呼び手が描く。 */
function TreeRow({
  node,
  rel,
  projectDir,
  expanded,
  onToggle,
}: {
  node: Pick<TreeNode, "name" | "type">
  rel: string
  /** プロジェクトルートの絶対パス。行の絶対パスとプレビュー用の相対パスに使う。 */
  projectDir: string
  expanded: boolean
  onToggle?: () => void
}) {
  useUiTranslation()
  // 共通の画面（#3140）。閉じている間はダイアログを一切マウントしない。
  const [previewOpen, setPreviewOpen] = useState(false)
  // 画面を出さずに既定のアプリで開いて、開けなかったときの案内。
  const [openError, setOpenError] = useState<string | null>(null)
  const isFolder = node.type === "folder"
  // 種類ごとの動きの表（#3140）。表にない拡張子は null で、クリックしても何もしない。
  const fileKind = isFolder ? null : fileKindOf(node.name)
  const path = `${projectDir}/${rel}`
  const { paths, toggle } = useSelectedPaths()
  // selectedPaths は「AI コンポーザへ添付するパス」であり、ツリーの開閉（ナビゲーション）とは
  // 別の意図。両者を同じ行クリックに載せると「開く操作か AI に渡す操作か」が判別できないため、
  // 行クリックはナビゲーションに寄せ、添付は File/Folder アイコン自体をトグルにする（#1924）。
  const attached = paths.includes(path)

  // hover の中立グレーは非添付行のみ。添付行は hover でグレーに戻さず primary 系のまま一段濃くする。
  const rowClass = cn(
    "group flex items-center rounded-md text-xs text-sidebar-foreground",
    !attached && "hover:bg-sidebar-accent",
    attached && "bg-primary/15 text-primary font-medium hover:bg-primary/20 dark:bg-primary/25 dark:hover:bg-primary/30"
  )

  // AI への添付トグル（#1924）。行末の別ボタンではなく、File/Folder アイコン自体が担う:
  // 通常時はファイル種別アイコンを表示し、ホバー時（または添付済みなら常時）📎 に差し替える。
  // 切り替えのトリガーは「行全体」への hover（rowClass の group）であり、アイコン自身への
  // hover に絞らない（PR #2124 レビュー指摘）。emphasize はフォルダの開閉状態を引き継ぐ。
  const clipIcon = (typeIcon: React.ReactNode, emphasize = false) => (
    <button
      type="button"
      onClick={() => toggle(path)}
      title={attached ? uiT("AI への添付を外す") : uiT("AI に添付する")}
      aria-pressed={attached}
      className={cn(
        "shrink-0 rounded p-1 transition-colors hover:bg-sidebar-accent hover:text-primary",
        attached ? "text-primary" : emphasize ? "text-foreground" : "text-muted-foreground"
      )}
    >
      {attached ? (
        <Paperclip className="size-4" />
      ) : (
        <>
          <span className="group-hover:hidden">{typeIcon}</span>
          <Paperclip className="hidden size-4 group-hover:block" />
        </>
      )}
    </button>
  )

  if (!isFolder) {
    const nameClass = "min-w-0 flex-1 truncate px-2 py-1.5 text-left"
    return (
      <div className={rowClass}>
        {clipIcon(<File className="size-4" />)}
        {/* ファイル本体クリック＝種類ごとの動きの表（#3140）に従う。共通の画面を開くか、画面を出さずに
            既定のアプリで開く。表にない拡張子は従来どおり no-op（フォーカス可能な no-op ボタンを増やさない
            ため button にもしない）。添付はアイコン、フォルダを開くのは ↗ ボタンで、3 操作の意図は分離したまま。 */}
        {fileKind ? (
          <button type="button" title={path} className={nameClass} onClick={() => {
            if (fileKind.onClick === "preview") return setPreviewOpen(true)
            setOpenError(null)
            void openWithDefaultApp(projectDir, rel, "tree").then(setOpenError)
          }}>
            {node.name}
          </button>
        ) : (
          <div title={path} className={nameClass}>
            {node.name}
          </div>
        )}
        {openError && <span role="alert" title={openError} className="shrink-0 pr-2 text-xs text-destructive">{uiT("開けませんでした")}</span>}
        {previewOpen && (
          <FilePreviewDialog projectDir={projectDir} relPath={rel} onOpenChange={setPreviewOpen} from="tree" />
        )}
      </div>
    )
  }

  // フォルダ行（アイコン＋シェブロン＋名前）。名前ボタンのクリック＝開閉、アイコンは AI 添付トグル。
  // ↗ はフォルダを OS 標準ファイラーで開く（#1243）。長い名前でも見えている範囲の右端に留める
  // （#3139）。名前の上に重なるため、ペインの見た目を不透明に作り直した下地に行と同じ背景色を重ね、
  // 出ていない間は名前を隠さないよう opacity は下地ごと切り替える。
  return (
    <div className={rowClass}>
      {clipIcon(expanded ? <FolderOpen className="size-4" /> : <Folder className="size-4" />, expanded)}
      <button
        type="button"
        onClick={onToggle}
        title={expanded ? uiT("閉じる") : uiT("開く")}
        aria-expanded={expanded}
        className="flex min-w-0 flex-1 items-center gap-1.5 py-1.5 pr-1 text-left"
      >
        {expanded ? (
          <ChevronDown className="size-4 shrink-0 text-foreground" />
        ) : (
          <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
        )}
        <span className="truncate font-medium">{node.name}</span>
      </button>
      <div className="sticky -right-2 -mr-2 shrink-0 self-stretch bg-app-backdrop opacity-0 group-hover:opacity-100 has-[:focus-visible]:opacity-100">
        <div className="h-full bg-sidebar pr-2">
          <div
            className={cn(
              "flex h-full items-center rounded-r-md pr-1",
              attached
                ? "bg-primary/15 group-hover:bg-primary/20 dark:bg-primary/25 dark:group-hover:bg-primary/30"
                : "group-hover:bg-sidebar-accent"
            )}
          >
            <button
              type="button"
              onClick={() => {
                // reject を握り潰すと「押しても無反応」になり回帰に気づけないため、失敗は必ずログに出す（#1287）。
                openFolderContents(projectDir, path).catch((e) => {
                  console.error(`フォルダを開けませんでした: ${path}`, e)
                })
              }}
              title={uiT("Finder / Explorer で開く")}
              className="block rounded p-1 text-muted-foreground transition-colors hover:text-primary"
            >
              <ExternalLink className="size-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

// ml+border+pl の合計を旧 14px/depth に揃え、境界に縦のガイド線を通す。
const CHILDREN_CLASS = `ml-[6px] ${TREE_GUIDE_CLASS} pl-[8px]`
// CHILDREN_CLASS の 1 階層ぶんの字下げ（6 + 1 + 8）。お知らせの最大幅から引く。
const TREE_INDENT_PX = 15

/** 通常表示の 1 項目。フォルダは開いたときに直下だけを取得する（#1656）。 */
function LazyItem({ entry, rel }: { entry: DirEntry; rel: string }) {
  const ctx = useContext(TreeContext)!
  const expanded = entry.type === "folder" && ctx.isOpen(rel)
  return (
    <div>
      <TreeRow node={entry} rel={rel} projectDir={ctx.projectDir} expanded={expanded} onToggle={() => ctx.toggle(rel)} />
      {expanded && (
        <div className={CHILDREN_CLASS}>
          <LazyChildren rel={rel} />
        </div>
      )}
    </div>
  )
}

function LazyChildren({ rel }: { rel: string }) {
  useUiTranslation()
  const ctx = useContext(TreeContext)!
  const result = ctx.dirs.get(rel)
  const depth = rel ? rel.split("/").length : 0
  if (!result) return <LoadingNotice className="px-2 py-1.5 text-xs" depth={depth} />
  if (result.status === "error") {
    return <FailureNotice className="px-2 py-1.5 text-xs" depth={depth} message={result.message} onRetry={() => ctx.retry(rel)} />
  }
  // ルート（rel が空）が空のときは、ペインの側が別の案内を出すので、ここでは枝だけを扱う。
  if (rel && result.entries.length === 0) return <EmptyNotice className="px-2 py-1.5 text-xs" depth={depth} />
  return (
    <>
      {result.entries.map((entry) => (
        <LazyItem key={entry.name} entry={entry} rel={childRel(rel, entry.name)} />
      ))}
    </>
  )
}

/** 検索中の 1 項目。全体の列挙から絞り込んだ結果を、祖先を開いた状態で描く。 */
function SearchItem({ node, rel, projectDir }: { node: TreeNode; rel: string; projectDir: string }) {
  return (
    <div>
      <TreeRow node={node} rel={rel} projectDir={projectDir} expanded={node.type === "folder"} />
      {node.type === "folder" && node.children && node.children.length > 0 && (
        <div className={CHILDREN_CLASS}>
          {node.children.map((child) => (
            <SearchItem key={child.name} node={child} rel={childRel(rel, child.name)} projectDir={projectDir} />
          ))}
        </div>
      )}
    </div>
  )
}

// 名前の部分一致でツリーを絞り込む。フォルダ自身が一致した場合は配下を無条件に残し
// （一致フォルダの中身を丸ごと見せる）、フォルダが不一致でも子孫に一致があれば
// その子孫だけを残した上でフォルダ自体は残す（祖先として表示するため）。
function filterTree(nodes: TreeNode[], keyword: string): TreeNode[] {
  const result: TreeNode[] = []
  for (const node of nodes) {
    const selfMatches = node.name.toLowerCase().includes(keyword)
    if (node.type === "folder") {
      const children = selfMatches ? node.children ?? [] : filterTree(node.children ?? [], keyword)
      if (selfMatches || children.length > 0) result.push({ ...node, children })
    } else if (selfMatches) {
      result.push(node)
    }
  }
  return result
}

const EMPTY_DIRS: Dirs = new Map()

// 右ペイン: 選択中プロジェクトのフォルダツリー。onClose で最小化できる。
// ProjectTree は対応する page を持たない右ペインのコントローラのため、CLAUDE.md の
// layer 例外（panel / response-block 実体に相当）に従い lib の I/O 関数を直接呼ぶ。
type ProjectTreeProps = {
  project: ProjectEntry | null
  /** 外からの読み直しの合図（#3258）。値が変わると、フォーカス復帰と同じく表示を消さずに読み直す。 */
  refreshSignal?: number
  onClose: () => void
}

/**
 * 右ペインのプロジェクトツリー。枠（PaneFrame）は常に描き、閉じている間は中身（読み取りを含む）を
 * 描かずに開き直す帯だけを残す（Issue #354）。
 */
export function ProjectTree(props: ProjectTreeProps) {
  return (
    <PaneFrame paneId="project-tree" className="border-l border-sidebar-border bg-sidebar">
      <ProjectTreeBody {...props} />
    </PaneFrame>
  )
}

function ProjectTreeBody({ project, refreshSignal = 0, onClose }: ProjectTreeProps) {
  useUiTranslation()
  const projectPath = project?.path ?? null
  // 案件を選ぶたびに session を進める（A → B → A の 2 回目の A も別の session）。描画中に
  // 前回の選択と比べて導出し、effect で同期 setState を呼ばない。
  const [selected, setSelected] = useState({ path: projectPath, session: 0 })
  let session = selected.session
  if (selected.path !== projectPath) {
    session = selected.session + 1
    setSelected({ path: projectPath, session })
  }
  const [state, setState] = useState<TreeState>({ session: 0, dirs: EMPTY_DIRS, full: null })
  // 開いているフォルダ（相対パス）。検索中も変えないので、検索を解除すると元の開き方に戻る。
  const [openDirs, setOpenDirs] = useState<{ session: number; open: string[] }>({ session: 0, open: [] })
  // 読み直しの世代（#1334）。フォーカス復帰・手動更新で上げ、表示中の枝を取り直す。
  const [refetchSignal, setRefetchSignal] = useState(0)
  const gen = refetchSignal + refreshSignal
  // 「すべて開く」は全体の列挙を待ってから開く。待っている session の印。
  const [expandAllFor, setExpandAllFor] = useState<number | null>(null)
  const expandAllRef = useRef<number | null>(null)
  const [query, setQuery] = useState("")
  const keyword = query.trim().toLowerCase()
  const searchActive = keyword.length > 0

  // 取得中の要求。キーは案件と枝（全体の列挙は案件）だけで、世代も session も含めない。
  // 同じ枝を同時に 2 本読まず、読み直しや選び直しは今の要求が終わってから出す（AC-6）。
  // 終わるたびに settled を進めて、取り直しが要るかを effect に見直させる。
  const inflight = useRef(new Set<string>())
  const [settled, setSettled] = useState(0)
  // 応答が届いた時点の session と照らし、選び直す前の結果を捨てる（AC-8）。
  const currentSession = useRef(session)
  const selection = useRef<{ path: string; startedAt: number } | null>(null)

  const dirs = state.session === session ? state.dirs : EMPTY_DIRS
  const full = state.session === session ? state.full : null
  const open = useMemo(() => (openDirs.session === session ? openDirs.open : []), [openDirs, session])

  useEffect(() => {
    currentSession.current = session
  }, [session])

  // 選択からルートが表示されるまでの時間を applog に残す（列挙の時間は Rust が別に残す）。
  useEffect(() => {
    const previous = selection.current
    // 開発時の StrictMode は同じ選択で effect を 2 回走らせる。同じ選択なら測り始めを保つ。
    if (previous?.path === projectPath) return
    if (previous) recordTreeTiming({ action: "render", outcome: "stale", elapsed_ms: performance.now() - previous.startedAt })
    selection.current = projectPath ? { path: projectPath, startedAt: performance.now() } : null
  }, [projectPath])

  const root = dirs.get("")
  useEffect(() => {
    const pending = selection.current
    if (!pending || pending.path !== projectPath || !root) return
    selection.current = null
    recordTreeTiming(
      root.status === "ready"
        ? { action: "render", outcome: "ready", elapsed_ms: performance.now() - pending.startedAt, entries: root.entries.length }
        : { action: "render", outcome: "failed", elapsed_ms: performance.now() - pending.startedAt, kind: root.kind }
    )
  }, [projectPath, root])

  /** session の state を更新する。古い session の結果は捨て、新しい session なら空から始める。 */
  const updateSession = useCallback((target: number, update: (prev: TreeState) => TreeState) => {
    setState((prev) => {
      if (prev.session > target) return prev
      return update(prev.session === target ? prev : { session: target, dirs: EMPTY_DIRS, full: null })
    })
  }, [])

  // 遅れて届いた古い世代の結果でも、表示中より新しければ差し替える（読み直しが続いても表示は進む）。
  const applyDir = useCallback((target: number, rel: string, result: DirResult) => {
    updateSession(target, (base) => {
      const existing = base.dirs.get(rel)
      if (existing && existing.gen > result.gen) return base
      return { ...base, dirs: new Map(base.dirs).set(rel, result) }
    })
  }, [updateSession])

  // 表示中（ルートと、祖先がすべて開いているフォルダ）の枝のうち、未取得か世代が古いものを取る。
  const visible = useMemo(() => {
    const openSet = new Set(open)
    const result = [""]
    const walk = (rel: string) => {
      const listed = dirs.get(rel)
      if (listed?.status !== "ready") return
      for (const entry of listed.entries) {
        const path = childRel(rel, entry.name)
        if (entry.type === "folder" && openSet.has(path)) {
          result.push(path)
          walk(path)
        }
      }
    }
    walk("")
    return result
  }, [dirs, open])

  useEffect(() => {
    if (!projectPath) return
    for (const rel of visible) {
      const listed = dirs.get(rel)
      if (listed && listed.gen >= gen) continue
      const key = `${projectPath}\0${rel}`
      if (inflight.current.has(key)) continue
      inflight.current.add(key)
      const target = session
      const requested = gen
      listProjectDir(projectPath, rel)
        .then((listing) => {
          if (currentSession.current !== target) return
          applyDir(target, rel, { status: "ready", gen: requested, entries: listing.entries })
        })
        .catch((error: unknown) => {
          if (currentSession.current !== target) return
          const kind = error instanceof DirListError ? error.kind : "ipc"
          applyDir(target, rel, { status: "error", gen: requested, kind, message: error instanceof Error ? error.message : String(error) })
        })
        .finally(() => {
          inflight.current.delete(key)
          setSettled((n) => n + 1)
        })
    }
  }, [projectPath, session, visible, dirs, gen, settled, applyDir])

  // 全体が届いたら「すべて開く」を適用する。読めている枝はその結果を使い、深さの上限で
  // 打ち切られた枝だけを開いたときに取る。
  const applyExpandAll = useCallback((target: number, result: FullResult) => {
    if (result.status !== "ready") return
    const seeded = seedFromFull(result.tree, result.gen)
    updateSession(target, (base) => {
      const merged = new Map(base.dirs)
      for (const [rel, dir] of seeded.dirs) {
        const existing = merged.get(rel)
        if (!existing || existing.gen <= dir.gen) merged.set(rel, dir)
      }
      return { ...base, dirs: merged }
    })
    setOpenDirs({ session: target, open: seeded.folders })
    expandAllRef.current = null
    setExpandAllFor(null)
  }, [updateSession])

  // 検索中・「すべて開く」の待ちの間だけ全体を取る。検索語の入力ごとには取り直さない（AC-9）。
  const wantFull = searchActive || (expandAllFor !== null && expandAllFor === session)
  useEffect(() => {
    if (!projectPath || !wantFull) return
    if (full && full.gen >= gen) return
    const key = `${projectPath}\0full`
    if (inflight.current.has(key)) return
    inflight.current.add(key)
    const target = session
    const requested = gen
    const startedAt = performance.now()
    const apply = (result: FullResult) =>
      updateSession(target, (base) => (base.full && base.full.gen > result.gen ? base : { ...base, full: result }))
    listTree({ repoRoot: REPO_ROOT, projectDir: projectPath })
      .then((tree) => {
        const stale = currentSession.current !== target
        recordTreeTiming({ action: "full_list", outcome: stale ? "stale" : "ready", elapsed_ms: performance.now() - startedAt, entries: countNodes(tree) })
        if (stale) return
        const result: FullResult = { gen: requested, status: "ready", tree }
        apply(result)
        if (expandAllRef.current === target) applyExpandAll(target, result)
      })
      .catch((e: unknown) => {
        const stale = currentSession.current !== target
        recordTreeTiming({ action: "full_list", outcome: stale ? "stale" : "failed", elapsed_ms: performance.now() - startedAt, kind: "cli" })
        if (stale) return
        apply({ gen: requested, status: "error", message: e instanceof Error ? e.message : String(e) })
      })
      .finally(() => {
        inflight.current.delete(key)
        setSettled((n) => n + 1)
      })
  }, [projectPath, session, wantFull, full, gen, settled, updateSession, applyExpandAll])

  // ウィンドウが focus を取り戻したら表示中の枝を取り直す（#1334）。表示は消さずに差し替える。
  useEffect(() => {
    const unlisten = getCurrentWindow().onFocusChanged(({ payload: focused }) => {
      if (focused) setRefetchSignal((n) => n + 1)
    })
    return () => {
      unlisten.then((f) => f())
    }
  }, [])

  const context = useMemo<TreeContextValue | null>(() => {
    if (!projectPath) return null
    const openSet = new Set(open)
    return {
      projectDir: projectPath,
      dirs,
      isOpen: (rel) => openSet.has(rel),
      toggle: (rel) =>
        setOpenDirs((prev) => {
          const current = prev.session === session ? prev.open : []
          return {
            session,
            open: current.includes(rel) ? current.filter((p) => p !== rel) : [...current, rel],
          }
        }),
      retry: (rel) =>
        setState((prev) => {
          if (prev.session !== session) return prev
          const next = new Map(prev.dirs)
          next.delete(rel)
          return { ...prev, dirs: next }
        }),
    }
  }, [projectPath, session, dirs, open])

  const visibleSearch = useMemo(
    () => (searchActive && full?.status === "ready" ? filterTree(full.tree, keyword) : null),
    [searchActive, full, keyword]
  )

  const retryFull = () =>
    setState((prev) => (prev.session === session ? { ...prev, full: null } : prev))

  const body = () => {
    if (!project || !projectPath || !context) {
      return (
        <p className="px-2 py-4 text-sm text-muted-foreground">
          {uiT("左のメニューからプロジェクトを選択してください。")}</p>
      )
    }
    if (searchActive) {
      if (!full) return <LoadingNotice className="px-2 py-4 text-sm" />
      if (full.status === "error") return <FailureNotice className="px-2 py-4 text-sm" message={full.message} onRetry={retryFull} />
      if (visibleSearch && visibleSearch.length === 0) {
        return (
          <p className="px-2 py-4 text-sm text-muted-foreground">
            {uiT("一致するファイル・フォルダがありません。")}</p>
        )
      }
      return (
        <div className="min-w-max">
          {visibleSearch?.map((node) => (
            <SearchItem key={node.name} node={node} rel={node.name} projectDir={projectPath} />
          ))}
        </div>
      )
    }
    if (!root) return <LoadingNotice className="px-2 py-4 text-sm" />
    if (root.status === "error") {
      return <FailureNotice className="px-2 py-4 text-sm" message={root.message} onRetry={() => context.retry("")} />
    }
    if (root.entries.length === 0) {
      return (
        <p className="px-2 py-4 text-sm text-muted-foreground">
          {uiT("表示できるファイル・フォルダがありません。")}</p>
      )
    }
    return (
      <TreeContext.Provider value={context}>
        {expandAllFor === session && full?.status !== "error" && <LoadingNotice className="px-2 pb-2 text-xs" />}
        {expandAllFor === session && full?.status === "error" && (
          <FailureNotice className="px-2 pb-2 text-xs" message={full.message} onRetry={retryFull} />
        )}
        <div className="min-w-max">
          <LazyChildren rel="" />
        </div>
      </TreeContext.Provider>
    )
  }

  return (
    <>
      {/* ヘッダー */}
      <div className="flex h-14 shrink-0 items-center justify-between border-b border-sidebar-border px-4">
        <div className="flex min-w-0 items-center gap-2 text-sidebar-foreground">
          <Folder className="h-4 w-4 shrink-0" />
          <h2 className="truncate font-semibold">{project?.name ?? uiT("プロジェクト")}</h2>
        </div>
        <div className="flex items-center gap-1">
          {project && projectPath && (
            <Button
              variant="ghost"
              size="icon"
              onClick={() => {
                // 明示ローディング: 取得結果を落として読み込み中を出す。開いている枝は開いたまま取り直す。
                setState({ session, dirs: EMPTY_DIRS, full: null })
                setRefetchSignal((n) => n + 1)
              }}
              className="h-8 w-8 text-sidebar-foreground hover:bg-sidebar-accent"
              title={uiT("更新")}
            >
              <RefreshCw className="h-4 w-4" />
            </Button>
          )}
          <Button
            variant="ghost"
            size="icon"
            onClick={() => {
              if (!projectPath) return
              if (full?.status === "ready" && full.gen >= gen) applyExpandAll(session, full)
              else {
                if (full?.status === "error") retryFull()
                expandAllRef.current = session
                setExpandAllFor(session)
              }
            }}
            className="h-8 w-8 text-sidebar-foreground hover:bg-sidebar-accent"
            title={uiT("すべて開く")}
          >
            <ChevronsUpDown className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            onClick={() => {
              expandAllRef.current = null
              setExpandAllFor(null)
              setOpenDirs({ session, open: [] })
            }}
            className="h-8 w-8 text-sidebar-foreground hover:bg-sidebar-accent"
            title={uiT("すべて閉じる")}
          >
            <ChevronsDownUp className="h-4 w-4" />
          </Button>
          <PaneToggle paneId="project-tree" onClick={event => { event.preventDefault(); onClose() }} className="text-sidebar-foreground hover:bg-sidebar-accent" title={uiT("ツリーを閉じる")} />
        </div>
      </div>

      {/* 検索 */}
      {project && projectPath && (
        <div className="border-b border-sidebar-border p-2">
          <SidebarInput
            placeholder={uiT("ファイル・フォルダを検索")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      )}

      {/* ツリー */}
      <PaneViewport paneId="project-tree" className="@container p-2">
        {body()}
      </PaneViewport>
    </>
  )
}
