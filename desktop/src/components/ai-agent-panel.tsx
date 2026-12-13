import { ChatAttachmentDropZone } from "@/components/ai-agent/chat-attachment-drop-zone"
import { usePaneLayout, usePaneAvailability } from "@/hooks/pane-layout-provider"
import { PaneToggle, ScrollViewport } from "@/components/ui/pane"
import { translate as uiT } from "@/lib/i18n"
import { uiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { memo, useState, useCallback, useMemo, useRef, useEffect, useLayoutEffect, type ComponentProps, type ReactNode, type Ref } from "react"
import {
  Square,
  ChevronLeft,
  MousePointerClick,
  Sparkles,
  Loader2,
} from "lucide-react"
import { Button } from "@/components/ui/button"
import { Tabs, TabsList } from "@/components/ui/tabs"
import {
  ResponseBlockView,
  blockOwnsInput,
  type ResponseBlock,
  type SendOptions,
} from "@/components/ai-agent/response-blocks"
import { ChatGroup, ChatList, ChatRow } from "@/components/ai-agent/chat-list"
import { groupByStartMonth, monthKey, type MonthGroup } from "@/components/ai-agent/chat-history-groups"
import { AgentHeading, SuggestionSection } from "@/components/ai-agent/agent-heading"
import { DraftChatComposer } from "@/components/ai-agent/chat-composer"
import { useComposerDraft, type ComposerDraft } from "@/components/ai-agent/composer-draft"
import { ContextMeter } from "@/components/ai-agent/context-meter"
import { ChatAttachmentChips, ChatAttachmentPicker, SentAttachmentChips, pasteAttachments } from "@/components/ai-agent/chat-attachment-controls"
import { ReplyFrame, UserBubble, UserTurnRow } from "@/components/ai-agent/chat-turn"
import { PreflightNote, StatusNote } from "@/components/ai-agent/status-note"
import { composerMode, isPreparingLaunch } from "@/components/ai-agent/composer-policy"
import { reduceLaunch, type Launch, type LaunchEvent } from "@/components/ai-agent/launch-state"
import { deriveBackendBlocks } from "@/components/ai-agent/backend-blocks"
import { DobermanPane } from "@/components/ai-agent/doberman-pane"
import { useDobermanTabNotice } from "@/hooks/useDobermanChat"
import {
  AGENTS,
  CHAT_MODEL,
  SUGGESTIONS,
  residentAgentKinds,
  type AgentKind,
  type WorkspaceAgentKind,
  type Suggestion,
} from "@/components/ai-agent/agents"
import { AgentTab } from "@/components/ai-agent/agent-tab"
import { usePluginSuggestions } from "@/hooks/usePluginSuggestions"
import { PluginSuggestionGroups } from "@/components/ai-agent/plugin-suggestion-groups"
import { SelectedPathChips } from "@/components/ai-agent/selected-path-chips"
import { ShepherdPane } from "@/components/ai-agent/shepherd-pane"
import { SkillLaunchButton } from "@/components/ai-agent/skill-launch-button"
import { ThinkingIndicator } from "@/components/ai-agent/thinking-indicator"
import { useActiveProject, useSelectedPaths } from "@/components/layout"
import { useChatSurface } from "@/hooks/use-chat-surface"
import { useProjectType } from "@/hooks/use-project-type"
import { useRegisterAgentRuns, type AgentRunInput } from "@/hooks/useAgentRuns"
import { useWithdrawViewedNotifications } from "@/hooks/useCompletionNotifications"
import { useHuskyMentions } from "@/hooks/useHuskyMentions"
import { MentionList, MentionReview, MentionWatchBar } from "@/components/ai-agent/husky-mentions"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { needsUser } from "@/lib/husky-mentions"
import { useWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { loadHuskyChats, loadHuskyChatTurns, type JournalChat, type JournalTurn } from "@/lib/chat-journal"
import { ChatDeleteDialog } from "@/components/ai-agent/chat-delete-dialog"
import { ChatDeleteAction } from "@/components/ai-agent/chat-delete-action"
import { BindApproveDialog } from "@/components/ai-agent/bind-approve-dialog"
import { approveBind, listBinds } from "@/lib/binds"
import { deleteHuskyChat } from "@/lib/chat-delete"
import { startHuskyChat, sendHuskyPrompt, listHuskyJobs, getHuskyJob, stopHuskyTurn, closeHuskyChat, waitHuskyClosed, type HuskyJobSnapshot, type HuskyRetry, type HuskyTurnStatus } from "@/lib/husky-jobs"
import { parseHuskyJobView, type HuskyJobView } from "@/components/ai-agent/husky-job-view"
import { appendAppLog } from "@/lib/app-log"
import { useStopOnEscape } from "@/hooks/use-stop-on-escape"
import { useOnlineStatus } from "@/hooks/use-online-status"
import { REPO_ROOT } from "@/lib/repoRoot"
import { cn } from "@/lib/utils"
import { importedPrompt, promptWithAttachments, splitAttachmentPrompt } from "@/lib/chat-attachments"
import { useChatAttachmentDrafts } from "@/hooks/use-chat-attachment-drafts"

// ターンの起点 ＝ ユーザーの意図が発生した瞬間（#1416）。テキスト発話でもカード操作でも
// 「ユーザーがこのターンを始めた」ことに変わりはないので、同じ起点として画面に残す。
// これにより silent なサジェスト（ユーザー発話を作らない入口）にもターン境界ができる。
type TurnOrigin =
  // 入力欄・ランチャーカードから送った発話。attachments は右ツリーの選択パス（添付チップ）。
  | { kind: "prompt"; text: string; attachments?: string[]; missingAttachments?: string[] }
  // プロンプトを送らずカードだけを描く操作（silent サジェスト等）。label は操作の名前。
  | { kind: "action"; label: string }

// 会話の 1 ターン。起点 1 つに対して応答ブロックが 0..N 個ぶら下がる。
// 送信時だけ beginTurn() で起点を上端へ置く。応答の伸びへの追従は hook が扱う。
type Turn = {
  id: string
  turnKey?: string
  origin: TurnOrigin
  // 種別ごとの描画はレジストリ（response-blocks）に委ねる。
  blocks: ResponseBlock[]
  streaming?: boolean
  stopped?: boolean
  stopReason?: string
}

function stopLimitMessage(reason: string): string {
  switch (reason) {
    case "max_duration_seconds": return uiT("実行時間の上限に達したため停止しました。")
    case "max_model_responses": return uiT("親子の応答回数の上限に達したため停止しました。")
    case "max_turns": return uiT("実行回数の上限に達したため停止しました。")
    case "max_cost_usd": return uiT("Claude が推定した費用の上限に達したため停止しました。実際の請求額の上限ではありません。")
    default: return uiT("処理の上限に達したため停止しました。")
  }
}

type BlockAction = ComponentProps<typeof ResponseBlockView>["onAction"]
type TurnActionHandler = (key: string, source: "launcher" | "direct", ...args: Parameters<BlockAction>) => void

// 会話の 1 ターン（#166）。生成中の差分や入力欄の変化で画面全体が描き直されても、確定済みの
// ターンは props が変わらないので描画を省く。最新ターンだけが着地点・高さ・ランチャー・
// 生成中の表示を受け取る（それ以外には undefined を渡し、props を変えない）。
const HuskyTurn = memo(function HuskyTurn({ turn: t, fired, onAction, onShow, launcherActive = false,
  launcherAttachments, turnRef, anchorRef, minHeight, footer }: {
  turn: Turn
  fired: ReadonlySet<string>
  onAction: TurnActionHandler
  onShow: ComponentProps<typeof ResponseBlockView>["onShow"]
  launcherActive?: boolean
  launcherAttachments?: ComponentProps<typeof ResponseBlockView>["attachments"]
  turnRef?: Ref<HTMLDivElement>
  anchorRef?: Ref<HTMLDivElement>
  minHeight?: number
  footer?: ReactNode
}) {
  // uiT は購読を持たないので、memo の内側でも言語の切り替えで描き直すように購読する。
  useUiTranslation()
  return (
    <div ref={turnRef} style={minHeight !== undefined ? { minHeight } : undefined} className="space-y-3">
      {/* ターンの起点。最新ターンの起点がサーフェスの着地点になる（#1416）。 */}
      <UserTurnRow anchorRef={anchorRef} className="scroll-mt-4">
        {t.origin.kind === "prompt" ? (
          <UserBubble above={t.origin.attachments && t.origin.attachments.length > 0 && (
              <SentAttachmentChips paths={t.origin.attachments} missing={t.origin.missingAttachments} />
            )}>
            {t.origin.text}
          </UserBubble>
        ) : (
          // 発話ではない操作（silent サジェスト・カードのボタン）はチップで示す。
          // 吹き出しにしないのは「AI へ送った言葉」ではないため。
          <span className="inline-flex max-w-[85%] items-center gap-1.5 rounded-full border border-border px-3 py-1 text-xs text-muted-foreground">
            <MousePointerClick className="size-3 shrink-0" />
            <span className="truncate">{uiT(t.origin.label)}</span>
          </span>
        )}
      </UserTurnRow>
      {t.blocks.map((block, bi) => {
        // アクションカードの発火済み判定（#1416）。キーはターン内での位置で決まる。
        const key = `${t.id}#${bi}`
        const active = launcherActive && bi === 0
        return (
          <ReplyFrame key={key}>
            <ResponseBlockView
              block={block}
              launcherActive={active}
              attachments={launcherAttachments}
              fired={fired.has(key)}
              onAction={(...args) => onAction(key, active ? "launcher" : "direct", ...args)}
              onShow={onShow}
            />
          </ReplyFrame>
        )
      })}
      {t.streaming && <StatusNote tone="muted" className="px-2">{uiT("生成中")}</StatusNote>}
      {t.stopped && (t.stopReason ? (
        <div role="status" className="space-y-1 px-2">
          <StatusNote tone="muted">{stopLimitMessage(t.stopReason)}</StatusNote>
          <StatusNote tone="muted">{uiT("この回答と作成途中の成果物は未完了です。確認し、続ける場合は新しい依頼を入力してください。")}</StatusNote>
        </div>
      ) : <StatusNote tone="muted" className="px-2">{uiT("停止しました。途中の回答を保持しています。")}</StatusNote>)}
      {footer}
    </div>
  )
})

type Chat = {
  id: string
  title: string
  turns: Turn[]
  status: HuskyTurnStatus
  launch?: Launch
  chatKey?: string
  backend?: 'claude' | 'codex'
  jobId?: string
  generation?: number
  connection?: HuskyJobSnapshot["connection"]
  error?: string
  warnings?: HuskyJobSnapshot["warnings"]
  recordError?: string
  // 履歴から復元した会話が続きを送れるか（記録に再開 ID があるか。#174）。live の会話は undefined。
  resumable?: boolean
  draft?: { text: string; attachments?: string[] }
  activity?: string
  retry?: HuskyRetry
  turnStartedAt?: number
  contextUsage?: HuskyJobSnapshot["contextUsage"]
  // 保存済みの会話だけが持つ（#173）。history は本文の取得状態で、一覧には本文が無く選んだときに
  // 取得する（未取得・取得済み・失敗。取得中の重複は要求の ref で防ぐ）。startedAt は一覧の年月まとめに
  // 使う開始時刻（壊れた記録では空）。
  history?: "unloaded" | "loaded" | "error"
  startedAt?: string
}
const isBusy = (chat: Chat | undefined) => chat?.status === "submitted" || chat?.status === "streaming"

const nextId = () => crypto.randomUUID()

// 参照を安定させるための空配列。
const NO_TURNS: Turn[] = []

// このパネルが実バックエンドのターンを走らせる犬（#1395 の稼働 publish 対象）。
// meeting / plan は専用ペインが実行を持つので含まない。
// Only an unsaved empty chat has an owned default title. History titles remain raw.
function chatUiTitle(chat: Chat) {
  return !chat.chatKey && chat.turns.length === 0 && chat.title === "新しいチャット"
    ? uiT("新しいチャット") : chat.title
}

const BACKEND_AGENTS = ["work"] as const

// 各エージェントは空の「新しいチャット」だけを開いた状態で始める（サジェストが見える）。
// 旧モックの過去会話シードは、会話がプロジェクト毎になった（#1152）ことで
// プロジェクトの数だけ複製される意味の無いデータになるため廃止した。
function initialChatsFor(agent: AgentKind, workId: string): Chat[] {
  return [{ id: agent === "work" ? workId : `${agent}-new`, title: "新しいチャット", turns: [], status: "ready" }]
}

// 初期状態は AGENTS を走査して導出する（エージェント追加時にここを編集しない）。
const initialChats = (workId: string): Record<AgentKind, Chat[]> =>
  Object.fromEntries(AGENTS.map((a) => [a.kind, initialChatsFor(a.kind, workId)])) as Record<AgentKind, Chat[]>

const initialActiveIds = (workId: string): Record<AgentKind, string> =>
  Object.fromEntries(AGENTS.map((a) => [a.kind, a.kind === "work" ? workId : `${a.kind}-new`])) as Record<AgentKind, string>

// 会話リスト行のタイトル上限（#1731）。live 作成・journal 復元・中断再開の 3 経路が
// この 1 箇所を共有する。レール幅に合わせる切り詰めではなく（幅は横スクロールで賄う）、
// 行が無制限に伸びないための上限。
const CHAT_TITLE_MAX = 120

function chatTitle(prompt: string): string {
  const text = prompt.trim()
  return text.length > CHAT_TITLE_MAX ? text.slice(0, CHAT_TITLE_MAX) + "…" : text
}

// 題名の無い現行の会話の表示名（`husky list-chats` の UNTITLED_CHAT と同じ語。#174）。
const UNTITLED_CHAT = "無題の会話"
// 本文はあるが再開 ID の無い会話へ続きを送ろうとしたときの理由（#174 AC-5。Python 側の拒否と同じ文）。
const NOT_RESUMABLE = "この会話は再開用の記録が無いため続けられません。本文は読み返せます。続きは新しいチャットで依頼してください。"

// The chat record owns identity; the list carries no turns. Turns arrive when the chat is opened (#173).
function restoreChat(js: JournalChat): Chat {
  return {
    id: `work-${js.chat_key}`, chatKey: js.chat_key, backend: js.backend ?? undefined,
    // 題名は記録の値だけを使い、本文から導かない（#174）。
    title: js.title ?? (js.error ? "読み取りできない会話" : UNTITLED_CHAT),
    status: js.error ? "error" : "ready", recordError: js.error ?? undefined, resumable: js.resumable,
    error: js.error === "chat_deleting" ? "削除途中の会話です。削除をやり直してください。"
      : js.error ? "会話の記録を読み取れないため、この会話を続けられません。" : undefined,
    turns: [], startedAt: js.started_at, history: js.turn_count > 0 ? "unloaded" : "loaded",
  }
}

function restoreTurn(t: JournalTurn): Turn {
  const parsed = splitAttachmentPrompt(t.prompt)
  return { id: t.run_id ?? nextId(), turnKey: t.run_id ?? undefined,
    origin: { kind: "prompt", text: t.display_prompt ?? parsed.text,
      attachments: t.attachments?.map((a) => a.rel_path) ?? parsed.paths,
      missingAttachments: t.attachments?.filter((a) => a.missing).map((a) => a.rel_path) },
    blocks: deriveBackendBlocks(undefined, t.reply), stopped: t.stopped, stopReason: t.stop_reason }
}

// 保存済みの本文を、既に画面にあるターン（同じ会話のライブ更新）と turnKey で重ねずに前へ足す。
function withSavedTurns(chat: Chat, saved: Turn[]): Chat {
  const keys = new Set(chat.turns.map((t) => t.turnKey).filter(Boolean))
  return { ...chat, history: "loaded", turns: [...saved.filter((t) => !keys.has(t.turnKey)), ...chat.turns] }
}

// 画面中央に常設する AI エージェント制御パネル。
// エージェントをタブで切り替え、左の会話リストから過去のチャットを選んで操作する。
export function AiAgentPanel() {
  useUiTranslation()
  // A remounted renderer must not reuse a closed job for a new conversation.
  const [initialWorkId] = useState(() => `work-${nextId()}`)
  // 情報収集AI（シェパード）はチャットではなく会議コックピット（ShepherdPane、#1045）。
  // セットアップ未完了でもタブは開ける（gating は ShepherdPane 内の開始ボタン単位。#952 AC-2 の解消）。
  // selectedAgent はユーザーのタブ選択の生値。実際に描画するタブ（agent）は下で
  // 常駐犬（プロジェクト種別）に含まれるかを見て導出する（effect での setState を避ける）。
  // 生値は WorkspaceFocusProvider（#1395）が持つ。左ペインの Agent 一覧から
  // 「プロジェクト + 犬」を同時に指定できるようにするため、また画面遷移（/settings 往復）で
  // タブ選択を失わないため（#1191 の意図）。
  const { agent: selectedAgent, setAgent: setSelectedAgent, focusRequest } = useWorkspaceFocus()
  // 会話一覧と選択中会話 ID は「プロジェクトパス → エージェント」の 2 段キーで
  // 保持する（#1152）。チャットの実行対象（husky chat の cwd）はプロジェクト dir なので、
  // 会話サーフェスも同じ粒度で分離しないと、別プロジェクトの resumeSessionId を持ったまま
  // 送信して会話文脈と書き込み先がねじれる。プロジェクト未選択は "" キーに畳む。
  const [chatsByProject, setChatsByProject] = useState<Record<string, Record<AgentKind, Chat[]>>>({})
  const [historyByProject, setHistoryByProject] = useState<Record<string, "loaded" | "empty" | "error">>({})
  const [activeIdByProject, setActiveIdByProject] = useState<Record<string, Record<AgentKind, string>>>({})
  // 会話リストの開閉。犬とのチャット領域を広く使いたい時に折りたためる（#1047）。
  const paneLayout = usePaneLayout()
  const chatListOpen = paneLayout.opened["session-list"]
  const [openChatMenu, setOpenChatMenu] = useState<{
    project: string; id: string; kind: "dropdown" | "context"
  } | null>(null)
  const [launchAttachmentKeys, setLaunchAttachmentKeys] = useState<Record<string, string>>({})
  const [deleteTarget, setDeleteTarget] = useState<{ project: string; id: string; title: string } | null>(null)
  const [deletedByProject, setDeletedByProject] = useState<Record<string, { title: string; departed: boolean } | undefined>>({})
  const deleteInFlight = useRef(new Set<string>())
  const latestView = useRef({ project: "", agent: "work" as AgentKind })
  const latestChats = useRef(chatsByProject)
  const latestActiveIds = useRef(activeIdByProject)
  const latestComposerText = useRef<ComposerDraft | null>(null)
  const returnToSuggestionsRef = useRef(false)
  const suggestionsHeadingRef = useCallback((node: HTMLHeadingElement | null) => {
    if (node && returnToSuggestionsRef.current) {
      returnToSuggestionsRef.current = false
      node.focus()
    }
  }, [])
  // 右ツリーで選択したパス。作業支援AI のときだけ添付チップとして使う。
  const { paths: selectedPaths, toggle: togglePath, clear: clearPaths } = useSelectedPaths()
  // 左サイドバーで選択中のプロジェクト。作業支援AI（husky chat）の実行対象 dir になる。
  const activeProject = useActiveProject()
  // プロジェクト種別で常駐犬を出し分ける: software_dev はシェパード + パグ、
  // それ以外（strategy 等・未設定/取得中 null 含む）は従来 3 匹（パグなし）。
  const projectType = useProjectType(activeProject?.path)
  const residentKinds = useMemo(() => residentAgentKinds(projectType), [projectType])
  const visibleAgents = useMemo(() => AGENTS.filter((a) => residentKinds.includes(a.kind)), [residentKinds])
  // 選択中タブが常駐外になったら（例: software_dev プロジェクトへ切替で work が消えた）、
  // 常駐の先頭（情報収集AI）へ導出でフォールバックする。ユーザー選択の生値は保持する
  // ので、常駐に戻るプロジェクトへ切り替えれば元のタブが復元される。
  const { suggestions: pluginSuggestions } = usePluginSuggestions()
  // 作業支援AI（husky）のおすすめ操作は、内蔵の下に plugin ごとの折りたたみグループを足す（#2374）。
  // Plugin の項目も共通ランチャーを silent 表示し、開始時に prompt を送る。
  const agent = residentKinds.includes(selectedAgent) ? selectedAgent : residentKinds[0]
  // 発火済みのアクションカード（#1416）。要素は `${turnId}#${blockIdx}`（turn id はプロセス内で
  // 一意なのでプロジェクト・犬を跨いでも衝突しない）。カードは不変の記述子なので、発火の事実は
  // カードの外側であるここに持ち、実行ボタンを「実行済み」に差し替えて二度押しを防ぐ。
  const [firedActions, setFiredActions] = useState<ReadonlySet<string>>(new Set())
  const sending = useRef(new Map<string, Promise<HuskyJobSnapshot>>())
  // journal 復元済みのプロジェクト（#1159）。同じプロジェクトの再レンダー・StrictMode の
  // 二重実行で FS を読み直したり復元を重複追記したりしないためのガード。
  const hydratedProjectsRef = useRef<Set<string>>(new Set())
  // 未承認の bind（#2442）。project を開いたときに `project bind list --json` で取り、turn の前に
  // ダイアログで聞く。承認の実体は `project bind approve` の spawn（lib/binds）。turn の host は
  // 聞かず、未承認は preflight_warning で知らせるだけ。
  const [pendingBinds, setPendingBinds] = useState<{ paths: string[]; resolved: string[] } | null>(null)

  // 現在プロジェクトのエントリを lazy に導出する。書き込みは下の updateChats /
  // updateActiveIds が同じフォールバックで初期化するため、読み書きの見え方が一致する。
  const projectKey = activeProject?.path ?? ""
  // タブで知らせる件数と文言は犬が決める。いまは Doberman だけが持つ（Issue #121）。
  const planNotice = useDobermanTabNotice(projectKey)
  // チャットのメンション（#177）。見回りは provider が持ち、ここは開いた案件を知らせて結果を描くだけ。
  const huskyMentions = useHuskyMentions()
  const openMentions = huskyMentions?.open
  const huskyResident = residentKinds.includes("work")
  useEffect(() => {
    if (projectKey && huskyResident) openMentions?.(projectKey)
  }, [projectKey, huskyResident, openMentions])
  const projectMentions = huskyMentions?.projects[projectKey]
  const mentionsTodo = projectMentions?.mentions.filter(needsUser).length ?? 0
  const workNotice = { count: mentionsTodo, label: uiT("確認待ちのメンション {{count}} 件", { count: mentionsTodo }) }
  // 確認中のメンション。案件ごとに覚えず、案件を切り替えたら会話に戻す。
  const [openMention, setOpenMention] = useState<{ project: string; id: string } | null>(null)
  const [mentionEdits, setMentionEdits] = useState<Record<string, string>>({})
  const [mentionSource, setMentionSource] = useState<string | null>(null)
  const mention = agent === "work" && openMention?.project === projectKey
    ? projectMentions?.mentions.find((m) => m.id === openMention.id) : undefined
  useEffect(() => {
    if (!projectKey || agent !== "work") return
    let cancelled = false
    void listBinds(REPO_ROOT, projectKey)
      .then((res) => {
        if (cancelled || res.pending.length === 0) return
        setPendingBinds({ paths: res.pending, resolved: res.pendingResolved })
      })
      .catch((e: unknown) => {
        // applog への書き込み自体の失敗（test の jsdom では Tauri の invoke が無い）は握る。
        void appendAppLog(`[binds] list failed project=${projectKey} detail=${e instanceof Error ? e.message : String(e)}`).catch(() => {})
      })
    return () => {
      cancelled = true
      // project を離れたら、その project の未承認一覧は捨てる（次に開いたときに取り直す）。
      setPendingBinds(null)
    }
  }, [projectKey, agent])
  useLayoutEffect(() => {
    latestChats.current = chatsByProject
    latestActiveIds.current = activeIdByProject
    latestView.current = { project: projectKey, agent }
  }, [chatsByProject, activeIdByProject, projectKey, agent])
  const notice = agent === "work" ? deletedByProject[projectKey] : undefined
  const departedProjects = Object.keys(deletedByProject).filter((path) =>
    deletedByProject[path] && !deletedByProject[path]!.departed && (path !== projectKey || agent !== "work"))
  if (departedProjects.length > 0) {
    setDeletedByProject((prev) => {
      const next = { ...prev }
      for (const path of departedProjects) next[path] = { ...prev[path]!, departed: true }
      return next
    })
  } else if (notice?.departed) {
    const current = chatsByProject[projectKey] ?? initialChats(initialWorkId)
    const empty = current.work.find((s) => !s.chatKey && !isBusy(s) && s.turns.length === 0)
      ?? { id: `work-${nextId()}`, title: "新しいチャット", turns: [], status: "ready" as const }
    if (!current.work.includes(empty)) setChatsByProject((p) => ({ ...p, [projectKey]: { ...current, work: [empty, ...current.work] } }))
    setActiveIdByProject((p) => ({ ...p, [projectKey]: { ...(p[projectKey] ?? initialActiveIds(initialWorkId)), work: empty.id } }))
    setDeletedByProject((prev) => ({ ...prev, [projectKey]: undefined }))
    // 入力欄は、通知中（会話なし）から空の会話へ替わるので、会話ごとの下書きの入れ替えで空になる。
  }
  const chatsByAgent = chatsByProject[projectKey] ?? initialChats(initialWorkId)
  const activeIdByAgent = activeIdByProject[projectKey] ?? initialActiveIds(initialWorkId)

  // 初期行の ID はプロジェクト間で共通。離れた行のメニューを再入場時に復元しない。
  if (openChatMenu && (openChatMenu.project !== projectKey || agent !== "work" ||
      !chatListOpen || !chatsByAgent.work.some((s) => s.id === openChatMenu.id))) {
    setOpenChatMenu(null)
  }
  const changeChatMenu = (id: string, kind: "dropdown" | "context", open: boolean) => {
    setOpenChatMenu((current) => open ? { project: projectKey, id, kind }
      : current?.project === projectKey && current.id === id && current.kind === kind ? null : current)
  }
  // 現在プロジェクトの会話 state を更新する。projectKey を閉じ込めるので、送信後の
  // promise 継続（応答の書き戻し・tool 活動）は、ユーザーが途中で別プロジェクトへ切り替えて
  // いても送信元プロジェクトの会話へ正しく届く。
  const updateChats = useCallback(
    (updater: (prev: Record<AgentKind, Chat[]>) => Record<AgentKind, Chat[]>) => {
      setChatsByProject((prev) => ({ ...prev, [projectKey]: updater(prev[projectKey] ?? initialChats(initialWorkId)) }))
    },
    [projectKey, initialWorkId]
  )
  const updateActiveIds = useCallback(
    (updater: (prev: Record<AgentKind, string>) => Record<AgentKind, string>) => {
      setActiveIdByProject((prev) => ({ ...prev, [projectKey]: updater(prev[projectKey] ?? initialActiveIds(initialWorkId)) }))
    },
    [projectKey, initialWorkId]
  )

  // 左ペインの Agent 一覧から届いた「このスレッドを開く」要求を適用する（#1400）。要求は
  // 別プロジェクトを指しうるので projectKey ではなく要求のパスへ直接書く。effect ではなく
  // 描画時の state 調整パターンで畳み、react_hooks/set-state-in-effect を新たに持ち込まない。
  // nonce で 1 回だけ適用するため、適用後にユーザーが別スレッドを開いても引き戻されない。
  // 存在しないスレッド（履歴から消えた・別の犬 等）の要求は捨て、直前の選択をそのまま保つ。
  const [appliedThreadNonce, setAppliedThreadNonce] = useState(0)
  if (focusRequest?.target.kind === "thread" && focusRequest.nonce !== appliedThreadNonce) {
    const { projectPath: path, agent: kind, target } = focusRequest
    const chatId = target.chatId
    setAppliedThreadNonce(focusRequest.nonce)
    setOpenMention(null)
    if ((chatsByProject[path]?.[kind] ?? []).some((s) => s.id === chatId)) {
      if (kind === "work") setDeletedByProject((prev) => ({ ...prev, [path]: undefined }))
      setActiveIdByProject((prev) => ({
        ...prev,
        [path]: { ...(prev[path] ?? initialActiveIds(initialWorkId)), [kind]: chatId },
      }))
    }
  }

  // 実行中ターン（ハスキー / パグ）を稼働状態の観測点へ publish する（#1395）。プロジェクトを
  // 跨いで thinking の会話を全部拾うので、別プロジェクトを開いている間も、設定画面を
  // 経由した後も、左ペインの Agent 一覧に残り続ける。
  const runningTurns = useMemo(() => {
    const runs: AgentRunInput[] = []
    for (const [path, byAgent] of Object.entries(chatsByProject)) {
      if (!path) continue // プロジェクト未選択（"" キー）の会話は遷移先が無いので出さない
      for (const kind of BACKEND_AGENTS) {
        for (const s of byAgent[kind] ?? []) {
          if (!isBusy(s)) continue
          runs.push({
            id: `${path}::${kind}::${s.id}`,
            projectPath: path,
            agent: kind,
            // 一覧からの遷移でこのスレッドまで開けるようにする（#1400）。id 文字列を
            // 消費側にパースさせず、スレッド識別を専用フィールドで渡す。
            target: { kind: "thread", chatId: s.id },
            detail: s.title,
            startedAt: s.turnStartedAt ?? 0,
          })
        }
      }
    }
    return runs
  }, [chatsByProject])
  useRegisterAgentRuns(runningTurns)

  const chats = chatsByAgent[agent]
  const activeChat = notice ? undefined : chats.find((s) => s.id === activeIdByAgent[agent]) ?? (agent === "work" ? undefined : chats[0])
  // 前面で画面に出ている作業の終了通知を、OS の通知センターから取り下げる（#2618）。
  useWithdrawViewedNotifications(activeProject && agent !== "plan" ? {
    projectPath: activeProject.path,
    agent,
    target: activeChat && !mention && CHAT_MODEL[agent] === "threads"
      ? { kind: "thread", chatId: activeChat.id }
      : undefined,
  } : null)
  const inputTarget = `${projectKey}:${agent}:${activeChat?.id ?? ""}`
  // 入力中の文字列は入力欄が購読する会話ごとの下書きに置き、打鍵で画面全体を描き直さない（#166）。
  const composerText = useComposerDraft(inputTarget, activeChat?.draft?.text ?? "")
  useLayoutEffect(() => { latestComposerText.current = composerText }, [composerText])
  const turns = activeChat?.turns ?? NO_TURNS
  const { scrollRef, anchorRef, turnRef, turnMinHeight, beginTurn } = useChatSurface({
    anchor: "turn-start", conversationKey: `${projectKey}:${agent}:${activeChat?.id ?? ""}`,
  })
  const isThinking = isBusy(activeChat)
  const online = useOnlineStatus()
  // 保存済みの会話は本文を取得し終えるまで、入力欄もおすすめ操作も出さない（#173）。
  const historyPending = !!activeChat?.history && activeChat.history !== "loaded"
  const composer = activeChat?.recordError || historyPending ? "hidden" : composerMode(activeChat)
  const chatAttachmentKey = `${projectKey}::${activeChat?.id ?? ""}`
  const composerAttachmentKey = `${chatAttachmentKey}::composer`
  const launchAttachmentKey = launchAttachmentKeys[chatAttachmentKey]
  const attachmentDrafts = useChatAttachmentDrafts(activeProject?.path, agent === "work" && !!activeChat)
  const { release: releaseAttachments } = attachmentDrafts
  const composerDraft = attachmentDrafts.entries(composerAttachmentKey)
  const launchDraft = attachmentDrafts.entries(launchAttachmentKey ?? "")
  const importedSaved = composerDraft.flatMap((entry) => entry.saved ? [entry.saved] : [])
  const composerAttachments = attachmentDrafts.controls(composerAttachmentKey)
  const importUnready = composerAttachments.unready
  const launcherAttachments = launchAttachmentKey && agent === "work"
    ? attachmentDrafts.controls(launchAttachmentKey) : undefined
  const preparingLaunch = isPreparingLaunch(activeChat)
  // 汎用チャット（会話リスト + スレッド）を描画するか。meeting は ShepherdPane
  // （#1045）、journal モデルは専用ペインが本体を差し替える。
  const isThreadsChat = agent !== "meeting" && CHAT_MODEL[agent] === "threads"
  usePaneAvailability("session-list", isThreadsChat || agent === "plan")

  // 作業支援AI（husky）の過去会話を journal（1 ターン 1 ファイル、#1954）から
  // `husky list-chats` 経由で復元する。会話は Python 側が会話単位で書くだけで in-memory state には残らないため、
  // プロジェクトを開いた時に読み戻して threads の一覧へ復元する。空の「新しいチャット」は
  // 先頭に残し、復元会話はその後ろに新しい順で並べる。既存 id は追記しない
  // （StrictMode 二重実行・ユーザーが復元前に開始した会話を保護する）。
  useEffect(() => {
    if (!projectKey || hydratedProjectsRef.current.has(projectKey)) return
    hydratedProjectsRef.current.add(projectKey)
    void (async () => {
      try {
        // 新しい会話が先に来るよう降順で並べる（journal 記載順は開始の古い順）。
        const journal = await loadHuskyChats({ repoRoot: REPO_ROOT, projectDir: projectKey })
        const restored = journal.reverse().map(restoreChat)
        if (restored.length === 0) {
          setHistoryByProject((prev) => ({ ...prev, [projectKey]: "empty" }))
          return
        }
        setChatsByProject((prev) => {
          const current = prev[projectKey] ?? initialChats(initialWorkId)
          const work = current.work.map((live) => {
            const history = restored.find((item) => item.chatKey === live.chatKey)
            if (!history) return live
            const keys = new Set(live.turns.map((t) => t.turnKey).filter(Boolean))
            return { ...history, ...live, turns: [...history.turns.filter((t) => !keys.has(t.turnKey)), ...live.turns] }
          })
          const keys = new Set(work.map((item) => item.chatKey))
          return { ...prev, [projectKey]: { ...current, work: [...work, ...restored.filter((item) => !keys.has(item.chatKey))] } }
        })
        setHistoryByProject((prev) => ({ ...prev, [projectKey]: "loaded" }))
      } catch {
        // 通常利用は続けられるが、空の履歴とは区別する。stderr は app log へ。
        setHistoryByProject((prev) => ({ ...prev, [projectKey]: "error" }))
      }
    })()
  }, [projectKey, initialWorkId])

  // 保存済みの会話の本文は、その会話を開いたときだけ取得する（#173）。結果は要求したプロジェクトと
  // 会話の行へ書き戻し、選択中かどうかでは決めない（連続選択・プロジェクト切替で混ざらない）。
  // 取得中に会話が削除されていたら捨てる（遅れて届いた本文で行を復活させない）。
  const loadingTurns = useRef(new Set<string>())
  const unloadedChatKey = agent === "work" && activeChat?.history === "unloaded" ? activeChat.chatKey : undefined
  useEffect(() => {
    if (!projectKey || !unloadedChatKey) return
    const project = projectKey
    const chatKey = unloadedChatKey
    const request = `${project}::${chatKey}`
    if (loadingTurns.current.has(request)) return
    loadingTurns.current.add(request)
    void (async () => {
      let apply: (chat: Chat) => Chat
      try {
        const saved = (await loadHuskyChatTurns({ repoRoot: REPO_ROOT, projectDir: project, chatKey })).map(restoreTurn)
        apply = (chat) => withSavedTurns(chat, saved)
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error)
        void appendAppLog(`[husky_chat] history_turns_failed detail=${detail}`).catch(() => {})
        apply = (chat) => ({ ...chat, history: "error" })
      } finally {
        loadingTurns.current.delete(request)
      }
      setChatsByProject((prev) => {
        const current = prev[project]
        if (!current?.work.some((s) => s.chatKey === chatKey && s.history !== "loaded")) return prev
        return { ...prev, [project]: { ...current, work: current.work.map((s) =>
          s.chatKey === chatKey && s.history !== "loaded" ? apply(s) : s) } }
      })
    })()
  }, [projectKey, unloadedChatKey])
  const retryHistory = (id: string) =>
    updateChats((prev) => ({ ...prev, work: prev.work.map((s) => s.id === id && s.history === "error" ? { ...s, history: "unloaded" } : s) }))

  // 一覧の年月まとめの開閉（#173）。プロジェクトごとに画面を開いている間だけ覚える。既定は当月と日付不明だけを開く。
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({})
  const now = new Date()
  const currentMonth = monthKey(now.getFullYear(), now.getMonth() + 1)
  // 未保存の会話は見出しの外の先頭。保存済みの会話は開始の年月でまとめる。生成中の差分で描き直すたびに
  // まとめ直さないよう、会話の並びと当月が変わったときだけ計算する。
  const { unsavedChats, historyGroups } = useMemo(() => {
    const [year, month] = currentMonth.split("-").map(Number)
    return {
      unsavedChats: chats.filter((s) => s.history === undefined),
      historyGroups: groupByStartMonth(chats.filter((s) => s.history !== undefined), (s) => s.startedAt ?? "", new Date(year, month - 1, 1)),
    }
  }, [chats, currentMonth])
  const groupOpen = (key: string) => openGroups[`${projectKey}::${key}`] ?? (key === currentMonth || key === "unknown")
  const setGroupOpen = (key: string, open: boolean) => setOpenGroups((prev) => ({ ...prev, [`${projectKey}::${key}`]: open }))

  // アシスタント応答を対象ターンへ追記して thinking を解除する。複数ブロックを返す場合は同じ
  // ターンに並べて積む。
  // ここは beginTurn() を呼ばない——ターンの開始を宣言するのは起点を作る側だけという契約
  // （#2878）。読み戻し中の位置の保護と、末尾を見ている間の追従は hook が扱う。
  const appendAssistant = useCallback(
    (target: AgentKind, sid: string, turnId: string, blocks: ResponseBlock[]) => {
      updateChats((prev) => ({
        ...prev,
        [target]: prev[target].map((s) =>
          s.id === sid
            ? reduceLaunch(
                {
                  ...s,
                  turns: s.turns.map((t) => (t.id === turnId ? { ...t, blocks: [...t.blocks, ...blocks] } : t)),
                  status: "ready" as const,
                  activity: undefined,
                  turnStartedAt: undefined,
                },
                // 1 回の応答の終了。正常終了・確認質問・失敗のどれも同じ区切りとして扱う
                // （自由入力欄を戻すかは遷移表が決める）。
                { kind: "settle" }
              )
            : s
        ),
      }))
    },
    [updateChats]
  )

  // Rust owns connection lifetime. The renderer only projects snapshots into rows.
  const revisions = useRef(new Map<string, { generation: number; revision: number }>())
  const settled = useRef(new Set<string>())
  const reportChatError = useCallback((project: string, id: string, error: unknown) => {
    const message = error instanceof Error ? error.message : String(error)
    void appendAppLog(`[husky_chat] operation_failed detail=${message}`).catch(() => {})
    setChatsByProject((prev) => {
      const current = prev[project] ?? initialChats(initialWorkId)
      return { ...prev, [project]: { ...current, work: current.work.map((s) => s.id === id
        ? { ...s, status: "error", error: message } : s) } }
    })
  }, [initialWorkId])
  const applySnapshot = useCallback((project: string, job: HuskyJobSnapshot) => {
    // Closed snapshots settle an attached row; persisted records alone restore history.
    // Recreating rows from retained closed jobs would resurrect deleted conversations.
    if (job.connection === "closed" && !latestChats.current[project]?.work.some((s) => s.jobId === job.jobId)) return
    const previous = revisions.current.get(job.jobId)
    if (previous && (previous.generation > job.generation ||
      (previous.generation === job.generation && previous.revision >= job.revision))) return
    revisions.current.set(job.jobId, { generation: job.generation, revision: job.revision })
    const identity = job.view as { chatId?: string; title?: string } | null
    if (!identity?.chatId) return
    const sid = identity.chatId
    const historyId = latestChats.current[project]?.work.find((s) => job.chatKey && s.chatKey === job.chatKey)?.id
    if (historyId && historyId !== sid) setActiveIdByProject((prev) => {
      const active = prev[project] ?? initialActiveIds(initialWorkId)
      return active.work === historyId ? { ...prev, [project]: { ...active, work: sid } } : prev
    })
    const turn = job.turn
    const view = parseHuskyJobView(turn?.view)
    const resultKey = `${job.jobId}:${job.generation}:${turn?.requestId}`
    const firstResult = !!turn?.result && !settled.current.has(resultKey)
    if (turn?.result) settled.current.add(resultKey)
    // 停止操作で送らなかった場合（stop_result）と、送る前に会話側が止めた場合（outcome。再開 ID の欠損など #174）の
    // どちらも、provider に届いていないので発言を消して下書きへ戻す。
    const notSent = turn?.result?.stop_result === "not_sent" || turn?.result?.outcome === "not_sent"
    if (firstResult && notSent && view && latestView.current.project === project && latestView.current.agent === "work" &&
        (latestActiveIds.current[project]?.work ?? initialWorkId) === sid) latestComposerText.current?.set(view.text)
    setChatsByProject((prev) => {
      const current = prev[project] ?? initialChats(initialWorkId)
      if (job.connection === "closed" && !current.work.some((s) => s.jobId === job.jobId)) return prev
      const existing = current.work.find((s) => s.id === sid || (!!job.chatKey && s.chatKey === job.chatKey))
      const chat: Chat = existing ?? { id: sid, title: identity.title ?? "新しいチャット", turns: [], status: "ready" }
      const history = current.work.find((s) => s !== chat && job.chatKey && s.chatKey === job.chatKey)
      const liveKeys = new Set(chat.turns.map((t) => t.turnKey).filter(Boolean))
      let turns = [...(history?.turns ?? []).filter((t) => !liveKeys.has(t.turnKey)), ...chat.turns]
      if (turn && view) {
        const matches = (t: Turn) => t.id === turn.requestId || (!!turn.turnKey && t.turnKey === turn.turnKey)
        if (notSent) turns = turns.filter((t) => !matches(t))
        else {
          const prior = turns.find(matches)
          const updated: Turn = {
            id: turn.requestId, turnKey: turn.turnKey ?? undefined,
            origin: { kind: "prompt", text: view.text, attachments: view.attachments },
            blocks: turn.status === "error" ? []
              : turn.result ? deriveBackendBlocks(view.completionBlock, turn.result.text ?? "")
              : turn.text ? [{ type: "markdown", text: turn.text }] : [],
            streaming: !turn.result && turn.status === "streaming" && !!turn.text,
            stopped: !!turn.result?.stopped || turn.result?.stop_result === "stopped" || turn.result?.stop_result === "limit",
            stopReason: turn.result?.stop_result === "limit" ? turn.result.limit_name ?? undefined : undefined,
          }
          turns = prior ? turns.map((t) => matches(t) ? updated : t) : [...turns, updated]
        }
      }
      const awaitingSend = sending.current.has(`${project}:${sid}`) && chat.turns.at(-1)?.id !== turn?.requestId
      let next: Chat = { ...chat, id: sid, turns, jobId: job.jobId,
        generation: job.generation, chatKey: job.chatKey ?? chat.chatKey,
        backend: job.backend ?? chat.backend,
        warnings: job.warnings, connection: job.connection, title: job.title ?? history?.title ?? view?.title ?? chat.title,
        status: job.error ? "error" : awaitingSend ? chat.status : turn?.status ?? "ready", error: job.error ?? undefined,
        activity: turn?.activity?.hint ?? turn?.activity?.tool,
        retry: turn?.retry ?? undefined,
        contextUsage: job.contextUsage,
        turnStartedAt: view?.startedAt,
        ...(firstResult && notSent && view ? { draft: { text: view.text, attachments: view.attachments } } : {}),
      }
      if (!awaitingSend && (turn?.status === "ready" || turn?.status === "error")) next = reduceLaunch(next, { kind: "settle" })
      return { ...prev, [project]: { ...current, work: existing
        ? current.work.filter((s) => s !== history).map((s) => s === existing ? next : s) : [next, ...current.work] } }
    })
  }, [initialWorkId])
  useEffect(() => {
    let cancelled = false
    let polling = false
    const poll = async () => {
      if (polling) return
      polling = true
      for (const project of new Set([projectKey, ...Object.keys(latestChats.current)])) {
        if (!project || cancelled) continue
        try {
          const jobs = await listHuskyJobs(project)
          if (!cancelled) jobs.forEach((job) => applySnapshot(project, job))
        } catch (error) {
          void appendAppLog(`[husky_chat] snapshot_failed detail=${String(error)}`).catch(() => {})
        }
      }
      polling = false
    }
    void poll()
    const timer = setInterval(() => { void poll() }, 250)
    return () => { cancelled = true; clearInterval(timer) }
  }, [projectKey, applySnapshot])

  const ensureChat = useCallback(async (project: string, chat: Chat) => {
    const job = await startHuskyChat({ repoRoot: REPO_ROOT, projectDir: project,
      jobId: chat.jobId ?? `${project}:${chat.id}`, chatKey: chat.chatKey,
      backend: chat.backend,
      view: { chatId: chat.id, title: chat.title } })
    applySnapshot(project, job)
    return job
  }, [applySnapshot])
  const runBackendTurn = useCallback((params: {
    target: AgentKind; sid: string; turnId: string; projectDir: string; prompt: string
    chatKey?: string; completionBlock?: ResponseBlock; view: HuskyJobView
  }) => {
    const { sid, projectDir, turnId, prompt, view } = params
    const key = `${projectDir}:${sid}`
    const operation = (async () => {
      const chat = latestChats.current[projectDir]?.work.find((s) => s.id === sid)
        ?? { id: sid, title: view.title, turns: [], status: "ready" as const, chatKey: params.chatKey }
      const job = await ensureChat(projectDir, chat)
      const sent = await sendHuskyPrompt({ projectDir, jobId: job.jobId, requestId: turnId,
        text: prompt, view, generation: job.generation })
      applySnapshot(projectDir, sent)
      return sent
    })()
    sending.current.set(key, operation)
    void operation.catch((error) => reportChatError(projectDir, sid, error))
      .finally(() => { if (sending.current.get(key) === operation) sending.current.delete(key) })
  }, [ensureChat, applySnapshot, reportChatError])

  const sendText = useCallback(
    // 第 2 引数 completionBlock は「このターンが正常完了したら、応答本文の Markdown ではなく
    // この block を描画する」明示指定（#1149）。ルーチンの作成（routine-instruction-doc）
    // が使う。無ければ応答本文を Markdown で描画する。
    // silent block の即時描画は showBlock 経由。
    // 返り値は「このターンを起動できたか」。呼び出し元のアクションカードが発火済み判定に使う（#1416）。
    (raw: string, completionBlock?: ResponseBlock, opts?: SendOptions, source: "composer" | "launcher" | "direct" = "direct"): boolean => {
      const fromComposer = source === "composer"
      const sourceDraft = source === "composer" ? composerDraft : source === "launcher" ? launchDraft : []
      const excluded = new Set(opts?.excludePaths ?? [])
      const savedDraft = agent === "work" ? sourceDraft.flatMap((entry) => entry.saved && !excluded.has(entry.saved.relPath) ? [entry.saved] : []) : []
      const sourceUnready = sourceDraft.some((entry) => entry.status !== "saved")
      const text = raw.trim() || (savedDraft.length > 0 ? "添付資料の内容を確認してください。" : "")
      const sess = activeChat
      if (!text || !sess || sourceUnready) return false
      const target = agent
      // 実バックエンドが走るチャット（work: husky chat #1003）。
      const isBackendChat = target === "work"
      // 再入防止は会話単位のみ（#1952 でプロジェクト単位の直列化を撤去）。同一
      // プロジェクトの別スレッドは並走してよい（新しい版のフォルダはスキルが mkdir の排他で作る。#2915）。
      if (isBusy(sess) || sess.connection === "closing" || sess.recordError ||
          sending.current.has(`${projectKey}:${sess.id}`) || deleteInFlight.current.has(`${projectKey}::work::${sess.id}`)) return false
      const sid = sess.id
      // 閲覧はできても続けられない会話は、会話プロセスを起動せず理由を示し、入力と履歴をそのまま残す（#174 AC-5）。
      // 本文の有無は、読み込み前でも一覧の件数（history が "loaded" 以外）で分かる。
      if (target === "work" && sess.resumable === false && (sess.turns.length > 0 || sess.history !== "loaded")) {
        updateChats((prev) => ({ ...prev, work: prev.work.map((s) => s.id === sid ? { ...s, error: NOT_RESUMABLE } : s) }))
        return false
      }
      // 右ツリーの選択パスを添付として同梱する条件は犬ごとに違う。
      // - work（作業支援AI）: 既定 ON。共通ランチャーは選択したパスをそのまま添付する。
      // - dev（開発支援AI = パグ）: 既定 OFF。verb ごとに入力契約が異なり、Issue 番号を送る verb に
      //   ツリー選択が紛れ込むと事故になるため、明示的に attachPaths=true を渡すランチャー
      //   （要件定義書の作成 #1393 / 基本設計書の作成 #1415）のときだけ添付する
      // extraPaths（議事録ピッカー #1134 等、応答ブロックの明示指定）は抑制の対象外で、
      // ツリー選択と同じ添付機構（チップ + `対象パス:`）に合流させる。
      const wantsTreePaths = target === "work" ? opts?.attachPaths !== false : opts?.attachPaths === true
      const treePaths = wantsTreePaths ? selectedPaths : []
      const attach = isBackendChat ? [...new Set([...treePaths, ...(opts?.extraPaths ?? []), ...savedDraft.map((a) => a.relPath), ...(fromComposer ? sess.draft?.attachments ?? [] : [])])].filter((p) => !excluded.has(p)) : []
      // dev（パグ）: verb は「セッション確定済み ＞ メッセージ先頭の /verb ＞ support」。
      // セッション確定後は verb を跨がない（resume 文脈のねじれ防止）ため再解析しない。
      const turnId = nextId()
      const turn: Turn = {
        id: turnId,
        origin: { kind: "prompt", text, attachments: attach.length > 0 ? attach : undefined },
        blocks: [],
      }
      // 経過秒表示の起点は 1 回だけ取り、画面の state と job の再接続メモで同じ値を使う。
      const startedAt = Date.now()
      const title = sess.turns.length === 0 ? chatTitle(text) : sess.title
      // 送信は常に現在の会話へ追記する。先頭ターンなら会話名をその発話で更新する。
      updateChats((prev) => ({
        ...prev,
        [target]: prev[target].map((s) =>
          s.id === sid
            ? reduceLaunch(
                {
                  ...s,
                  title,
                  turns: [...s.turns, turn],
                  status: "submitted" as const, draft: undefined, error: undefined,
                  // 経過秒表示（#1036）は実バックエンドが走るターンのみ。
                  ...(isBackendChat ? { turnStartedAt: startedAt, activity: undefined } : {}),
                },
                // ターンの起動。プリセット由来なら実行中の局面へ進み、自由入力からの送信なら
                // 何も起きない（遷移表の idle 行）。
                { kind: "run" }
              )
            : s
        ),
      }))
      // ターンの開始をサーフェスへ宣言する（#1416）。ここが唯一のスクロール起点。
      beginTurn()
      composerText.set("")
      // 送信したら添付選択はクリアする（クリア対象は右ツリー選択のみ）。
      if (treePaths.length > 0) clearPaths()
      if (source !== "direct") {
        const key = source === "composer" ? composerAttachmentKey : launchAttachmentKey
        if (source === "launcher") setLaunchAttachmentKeys((prev) => { const next = { ...prev }; delete next[chatAttachmentKey]; return next })
        releaseAttachments(key ?? "", { attached: savedDraft,
          detached: sourceDraft.filter((entry) => entry.saved && excluded.has(entry.saved.relPath)) })
      }

      if (isBackendChat) {
        // 実バックエンド。ターン完了時の描画は「明示の completionBlock（ルーチンの作成）＞
        // 応答本文 Markdown」の 2 段で決める（deriveBackendBlocks）。
        const projectDir = activeProject?.path
        if (!projectDir) {
          appendAssistant(target, sid, turnId, [
            {
              type: "markdown",
              text: "プロジェクトが選択されていません。左のサイドバーからプロジェクトを選択してから送信してください。", uiMessage: uiMessage("プロジェクトが選択されていません。左のサイドバーからプロジェクトを選択してから送信してください。"),
            },
          ])
          // ターンは走っていないので発火済みにしない。プロジェクトを選び直せば同じカードから
          // もう一度実行できる。
          return false
        }
        // dev は初回送信のみ先頭の /verb を CLI サブコマンドへ解決済みなので依頼文だけを送る。
        // 添付パスはそのあとでプロンプト末尾に列挙する（work / dev 共通の添付機構）。
        const body = text
        const prompt = savedDraft.length > 0
          ? importedPrompt(body, attach, savedDraft)
          : promptWithAttachments(body, attach)
        runBackendTurn({
          target,
          sid,
          turnId,
          projectDir,
          prompt,
          chatKey: sess.chatKey,
          completionBlock,
          // 再接続メモ（#2121）。CLI へ渡す prompt ではなく**画面に出す依頼文**を持つ
          // （「対象パス:」の付与は表示ではなくプロンプト側の都合）。
          view: {
            chatId: sid,
            turnId,
            title,
            text,
            attachments: attach.length > 0 ? attach : undefined,
            startedAt,
            completionBlock,
          },
        })
        return true
      }

      // work / dev 以外（meeting / plan）はチャット UI を持たない（専用ペインが
      // 本体を差し替える、#1045）ため、ここには到達しない。到達し得るのは将来エージェント
      // を追加してチャット配線を忘れた場合のみ。
      appendAssistant(target, sid, turnId, [
        {
          type: "markdown",
          text: "このエージェントのチャット応答は未配線です。", uiMessage: uiMessage("このエージェントのチャット応答は未配線です。"),
        },
      ])
      return false
    },
    [
      agent,
      projectKey,
      activeChat,
      composerDraft,
      composerText,
      launchDraft,
      composerAttachmentKey,
      launchAttachmentKey,
      chatAttachmentKey,
      releaseAttachments,
      selectedPaths,
      clearPaths,
      activeProject,
      appendAssistant,
      updateChats,
      runBackendTurn,
      beginTurn,
    ]
  )

  // 局面の遷移（#1925）を現在の会話へ適用する。呼び出し側は「何が起きたか」だけを
  // 宣言し、自由入力欄を戻すかどうかは launch-state の遷移表が決める。応答終了（settle）だけは
  // 完了したターンの会話が対象なので appendAssistant 側で適用する。
  const dispatchLaunch = useCallback(
    (event: LaunchEvent) => {
      const sid = activeChat?.id
      if (!sid) return
      updateChats((prev) => ({
        ...prev,
        [agent]: prev[agent].map((s) => (s.id === sid ? reduceLaunch(s, event) : s)),
      }))
    },
    [agent, activeChat, updateChats]
  )

  // プロンプトを送らず、決定論的に block だけを即時描画する（silent なサジェストの入口）。
  // CLI ターンは走らせないが「ユーザーが操作した」ことには変わりないので、これも 1 ターンとして
  // 積む（#1416）。origin が action のターンは発話の吹き出しではなく操作チップとして描かれ、
  // 起点がビューポート最上部に固定されるため「押したのに何も起きない」ように見えなくなる。
  // label は操作の名前で、その会話の最初のターンなら会話名にもなる。
  const showBlock = useCallback(
    (block: ResponseBlock, label: string) => {
      const sess = activeChat
      if (!sess || isBusy(sess)) return
      const sid = sess.id
      updateChats((prev) => ({
        ...prev,
        [agent]: prev[agent].map((s) =>
          s.id === sid
            ? {
                ...s,
                title: s.turns.length === 0 ? label : s.title,
                turns: [...s.turns, { id: nextId(), origin: { kind: "action", label }, blocks: [block] }],
              }
            : s
        ),
      }))
      beginTurn()
    },
    [agent, activeChat, updateChats, beginTurn]
  )

  // 履歴のターンへ渡す操作は、描画のたびに作り直さない（#166）。sendText・showBlock は開いている
  // 会話や入力状態で作り直されるので、最新を ref で引く。呼ばれるのはクリック時だけ。
  const latestTurnActions = useRef({ sendText, showBlock })
  useLayoutEffect(() => { latestTurnActions.current = { sendText, showBlock } }, [sendText, showBlock])
  const onTurnAction = useCallback<TurnActionHandler>((key, source, prompt, blk, opts) => {
    if (latestTurnActions.current.sendText(prompt, blk, opts, source)) {
      setFiredActions((prev) => new Set(prev).add(key))
    }
  }, [])
  const onShowBlock = useCallback((block: ResponseBlock, label: string) => latestTurnActions.current.showBlock(block, label), [])

  // おすすめ操作（プリセット）の唯一の入口。silent は専用ランチャーを描くだけ、即時実行型は
  // そのままターンを走らせるが、「プリセット由来のターンに入った」の記録はどちらも launch
  // イベント 1 つに揃える（入口の種類が増えても記録の書き方は増やさない。#1925）。
  const startSuggestion = useCallback(
    (s: Suggestion) => {
      if (s.silent && s.block) {
        // 自由入力欄を畳む理由は「どのスキルか」ではなく「出したカードが入力を占有するか」。
        // 占有の宣言は種別ごとのレジストリ（response-blocks の BLOCK_TRAITS）が正本。
        if (blockOwnsInput(s.block)) {
          dispatchLaunch({ kind: "launch", draft: composerText.get() })
          if (agent === "work" && activeChat) setLaunchAttachmentKeys((prev) => ({ ...prev, [chatAttachmentKey]: `${chatAttachmentKey}::launch::${crypto.randomUUID()}` }))
        }
        showBlock(s.block, s.title)
        return
      }
      // 即時実行型は入力画面を挟まず実行中へ進む。起動できなかったとき（プロジェクト未選択等）は
      // 局面を戻し、自由入力欄が戻らない会話を残さない。
      dispatchLaunch({ kind: "launch", draft: composerText.get() })
      if (!sendText(s.prompt, s.block)) dispatchLaunch({ kind: "abort" })
    },
    [dispatchLaunch, showBlock, sendText, composerText, agent, activeChat, chatAttachmentKey]
  )

  // 実行前の取りやめ（#1925）。プリセット選択そのものを取り消して選択前の画面へ戻す。
  // タイトルとターン列の巻き戻しは遷移表（back）が持ち、ここは入力欄の持ち主として
  // 下書きの復元とフォーカスの行き先だけを引き受ける。
  const backFromLaunch = () => {
    if (!isPreparingLaunch(activeChat)) return
    returnToSuggestionsRef.current = true
    composerText.set(activeChat?.launch?.undo.draft ?? "")
    if (launchAttachmentKey) {
      releaseAttachments(launchAttachmentKey, { attached: [], detached: launchDraft })
      setLaunchAttachmentKeys((prev) => { const next = { ...prev }; delete next[chatAttachmentKey]; return next })
    }
    dispatchLaunch({ kind: "back" })
  }

  const cancel = useCallback(() => {
    if (!activeChat || agent !== "work") return
    const sess = activeChat
    void (async () => {
      const pending = sending.current.get(`${projectKey}:${sess.id}`)
      const job = pending ? await pending : undefined
      const jobId = job?.jobId ?? sess.jobId
      const generation = job?.generation ?? sess.generation
      if (jobId && generation !== undefined) await stopHuskyTurn(projectKey, jobId, generation)
    })().catch((error) => reportChatError(projectKey, sess.id, error))
  }, [agent, activeChat, projectKey, reportChatError])
  useStopOnEscape(
    agent === "work" && ((composer === "chat" && isThinking) || composer === "stop-only") && !mention && !pendingBinds && !deleteTarget,
    cancel,
    `${projectKey}:${activeChat?.id ?? ""}:${activeChat?.generation ?? ""}:${activeChat?.turns.at(-1)?.id ?? ""}`,
  )

  const endChat = (chat: Chat) => {
    if (chat.jobId && chat.generation !== undefined) void closeHuskyChat(projectKey, chat.jobId, chat.generation)
      .catch((error) => reportChatError(projectKey, chat.id, error))
  }

  // 新規会話を作成して選択する。中断ターンの疑似選択が残っていると新規チャットにまで
  // バナーが被って見えるため、ここで畳む（#2033）。
  const newChat = () => {
    setOpenMention(null)
    if (agent === "work") setDeletedByProject((prev) => ({ ...prev, [projectKey]: undefined }))
    // 現在の未使用チャットに留まる場合は ID・下書き・添付を維持する（#2512）。
    // 履歴の空行やおすすめ操作・停止復旧の途中は未使用とは扱わない。
    if (agent === "work" && activeChat && activeChat.turns.length === 0 &&
        !isBusy(activeChat) && activeChat.connection !== "closing" && !activeChat.launch) return
    const id = `${agent}-${nextId()}`
    const sess: Chat = { id, title: "新しいチャット", turns: [], status: "ready" }
    updateChats((prev) => ({ ...prev, [agent]: [sess, ...prev[agent]] }))
    updateActiveIds((prev) => ({ ...prev, [agent]: id }))
    // 入力欄は新しい会話（下書きなし）へ替わるので、会話ごとの下書きの入れ替えで空になる。
  }

  const selectChat = (id: string) => {
    setOpenMention(null)
    if (agent === "work") setDeletedByProject((prev) => ({ ...prev, [projectKey]: undefined }))
    updateActiveIds((prev) => ({ ...prev, [agent]: id }))
    // 別の会話へ替わるときは下書きごと入れ替わる。開いている会話を選び直したときだけ、その会話の下書きへ戻す。
    if (id === activeChat?.id) composerText.set(activeChat.draft?.text ?? "")
  }

  const canDelete = (s: Chat) => !isBusy(s) && s.connection !== "closing"
  const deleteDisabledReason = (s: Chat) => canDelete(s) ? null : "実行中の会話は削除できません"
  const requestDelete = async (project: string, id: string, confirmed = false) => {
    const targetId = `${project}::work::${id}`
    const rows = latestChats.current[project]?.work ?? initialChatsFor("work", initialWorkId)
    const snapshot = rows.find((s) => s.id === id)
    if (!snapshot || !canDelete(snapshot) || deleteInFlight.current.has(targetId) ||
        sending.current.has(`${project}:${id}`)) {
      if (confirmed) throw new Error("target unavailable")
      return
    }
    const { title } = snapshot
    // Only latest-state local rows without a persistence key bypass confirmation; history keeps the dialog.
    if (snapshot.chatKey && !confirmed) {
      setDeleteTarget({ project, id, title })
      return
    }
    deleteInFlight.current.add(targetId)
    try {
      if (snapshot.jobId && snapshot.connection !== "closed") {
        const generation = snapshot.generation ?? (await getHuskyJob(project, snapshot.jobId)).generation
        await closeHuskyChat(project, snapshot.jobId, generation)
        await waitHuskyClosed(project, snapshot.jobId)
      }
      if (snapshot.chatKey)
        await deleteHuskyChat({ repoRoot: REPO_ROOT, projectDir: project, chatKey: snapshot.chatKey! })
      const attachmentScope = `${project}::${id}`
      attachmentDrafts.discard((key) => key.startsWith(`${attachmentScope}::`))
      setLaunchAttachmentKeys((prev) => { const next = { ...prev }; delete next[attachmentScope]; return next })
      setChatsByProject((prev) => {
        const current = prev[project] ?? initialChats(initialWorkId)
        return { ...prev, [project]: { ...current, work: current.work.filter((s) => s.id !== id) } }
      })
      if ((latestActiveIds.current[project] ?? initialActiveIds(initialWorkId)).work === id) {
        // Empty selection/list stays valid until explicit navigation or reentry.
        setActiveIdByProject((prev) => {
          const current = prev[project] ?? initialActiveIds(initialWorkId)
          return current.work === id ? { ...prev, [project]: { ...current, work: "" } } : prev
        })
        const view = latestView.current
        setDeletedByProject((prev) => ({ ...prev, [project]: { title, departed: view.project !== project || view.agent !== "work" } }))
      }
    } finally { deleteInFlight.current.delete(targetId) }
  }

  // 会話一覧の 1 行。作業支援AI の行だけが「会話を終了」と削除のメニューを持つ。
  const chatRow = (s: Chat) => {
    const selected = !mention && s.id === activeChat?.id
    if (agent !== "work") return <ChatRow key={s.id} title={chatUiTitle(s)} selected={selected} onSelect={() => selectChat(s.id)} />
    const menuOpen = openChatMenu?.project === projectKey && openChatMenu.id === s.id
    const deleteAction = {
      disabledReason: deleteDisabledReason(s),
      onSelect: () => { void requestDelete(projectKey, s.id) },
    }
    return (
      <ChatRow key={`${projectKey}::${s.id}`} title={chatUiTitle(s)} selected={selected} onSelect={() => selectChat(s.id)}
        menu={{
          open: menuOpen ? openChatMenu.kind : null,
          onOpenChange: (kind, open) => changeChatMenu(s.id, kind, open),
          items: (Item) => <>
            <Item disabled={!s.jobId || s.connection === "closed" || s.connection === "closing"} onSelect={() => endChat(s)}>{uiT("会話を終了")}</Item>
            <ChatDeleteAction Item={Item} {...deleteAction} />
          </>,
        }} />
    )
  }
  const monthGroup = (m: MonthGroup<Chat>, nested = false) => (
    <ChatGroup key={m.key} nested={nested} label={uiT("{{year}}年{{month}}月", { year: m.year, month: m.month })} count={m.items.length}
      open={groupOpen(m.key)} onOpenChange={(open) => setGroupOpen(m.key, open)}>
      {m.items.map(chatRow)}
    </ChatGroup>
  )

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col">
      {pendingBinds && (
        <BindApproveDialog projectDir={projectKey} pending={pendingBinds.paths} pendingResolved={pendingBinds.resolved}
          onApprove={(path) => approveBind(REPO_ROOT, projectKey, path)}
          onClose={() => setPendingBinds(null)} />
      )}
      {deleteTarget && <ChatDeleteDialog targetId={`${deleteTarget.project}::work::${deleteTarget.id}`}
        targetTitle={deleteTarget.title} onClose={() => setDeleteTarget(null)}
        onConfirm={() => requestDelete(deleteTarget.project, deleteTarget.id, true)} />}
      {/* エージェント切り替えトグル */}
      <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2">
        {/* 会話リスト再展開アイコン。折りたたみ中だけ表示する。
            専用ペインは会話リストを持たないので出さない。 */}
        {(isThreadsChat || agent === "plan") && !chatListOpen && (
          <PaneToggle paneId="session-list"
            className="hidden h-8 w-8 shrink-0 md:inline-flex"
            title={uiT("会話一覧を開く")}
          />
        )}
        <Tabs
          value={agent}
          onValueChange={(v) => setSelectedAgent(v as WorkspaceAgentKind)}
          className="min-w-0 flex-1"
        >
          <TabsList className="w-full">
            {/* 全部の犬のタブを同じ組み方で並べる（AgentTab、Issue #124 / Issue #148）。 */}
            {visibleAgents.map((a) => (
              <AgentTab key={a.kind} kind={a.kind} notice={a.kind === "plan" ? planNotice : a.kind === "work" ? workNotice : undefined} />
            ))}
          </TabsList>
        </Tabs>
      </div>

      {/* シェパード本体（会議コックピット、#1045）。タブ切替でライブ会議セッションを
          失わないよう unmount せず CSS で隠す（会議はタブの裏でも継続する）。 */}
      <div className={cn("min-h-0 flex-1", agent === "meeting" ? "flex" : "hidden")}>
        <ShepherdPane avatarActive={agent === "meeting"} />
      </div>

      {/* ドーベルマン本体（計画・実績管理 = 文脈メンテ、#1947）。走行中ターンは DobermanChatProvider が
          持つが、編集中の本文カードを失わないよう他ペインと同様に unmount せず CSS で隠す。 */}
      <div className={cn("min-h-0 flex-1", agent === "plan" ? "flex" : "hidden")}>
        <DobermanPane avatarActive={agent === "plan"} />
      </div>

      {/* 本体: 左会話リスト + 右チャット（作業支援AI 等 threads モデル）。
          会話リストは折りたたみ可能（#1047） */}
      <div className={cn("min-h-0 flex-1", isThreadsChat ? "flex" : "hidden")}>
        {/* 会話リスト（選択中エージェントの会話のみ）。折りたたみ可能（#1047） */}
        {chatListOpen && (
          <ChatList createLabel={uiT("新しい会話")} onCreate={newChat} toggleTitle={uiT("会話一覧を閉じる")}>
            {agent === "work" && projectMentions && (
              <MentionList mentions={projectMentions.mentions} selectedId={mention?.id}
                onSelect={(id) => setOpenMention({ project: projectKey, id })} />
            )}
            {agent === "work" && projectKey && historyByProject[projectKey] !== "loaded" &&
              !(historyByProject[projectKey] === "empty" && chats.some((s) => s.chatKey)) && (
              <p className="flex items-center gap-2 px-3 py-2 text-xs text-muted-foreground" role="status">
                {historyByProject[projectKey] === undefined && <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />}
                {uiT(historyByProject[projectKey] === "error" ? "会話履歴を読み込めませんでした" : historyByProject[projectKey] === "empty" ? "過去の会話はありません" : "履歴を読み込み中…")}
              </p>
            )}
            {unsavedChats.map(chatRow)}
            {historyGroups.map((g) => g.kind === "year" ? (
              <ChatGroup key={g.key} label={uiT("{{year}}年", { year: g.year })} count={g.count}
                open={groupOpen(g.key)} onOpenChange={(open) => setGroupOpen(g.key, open)}>
                {g.months.map((m) => monthGroup(m, true))}
              </ChatGroup>
            ) : g.kind === "month" ? monthGroup(g) : (
              <ChatGroup key={g.key} label={uiT("日付不明")} count={g.items.length}
                open={groupOpen(g.key)} onOpenChange={(open) => setGroupOpen(g.key, open)}>
                {g.items.map(chatRow)}
              </ChatGroup>
            ))}
          </ChatList>
        )}

        {/* チャット */}
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          {mention && huskyMentions ? <>
            <div className="shrink-0 px-4 pt-3">
              <Button variant="ghost" size="sm" onClick={() => setOpenMention(null)} className="gap-1 px-2 text-xs text-muted-foreground">
                <ChevronLeft className="h-4 w-4" />
                {uiT("戻る")}</Button>
            </div>
            <MentionReview mention={mention} error={projectMentions?.errors[mention.id]}
              text={mentionEdits[`${projectKey}::${mention.id}`] ?? mention.answer ?? ""}
              onTextChange={(text) => setMentionEdits((prev) => ({ ...prev, [`${projectKey}::${mention.id}`]: text }))}
              onAction={(action, text) => huskyMentions.act(projectKey, mention, action, text)}
              onOpenSource={setMentionSource} />
            {mentionSource && (
              <MarkdownPreviewDialog projectDir={projectKey} relPath={mentionSource} open readOnly source="document-card"
                onOpenChange={(open) => { if (!open) setMentionSource(null) }} />
            )}
          </> : notice ? <p className="p-4">{uiT("「{{title}}」を削除しました", { title: notice.title })}</p> : <>
          {/* 実行前は選択を取りやめる。応答終了後は既存の新規会話導線。
              実行中の取りやめは「生成を停止」に集約する（#1925）。 */}
          {isThreadsChat && turns.length > 0 && !isThinking && (
            <div className="shrink-0 px-4 pt-3">
              <Button
                variant="ghost"
                size="sm"
                onClick={preparingLaunch ? backFromLaunch : newChat}
                className="gap-1 px-2 text-xs text-muted-foreground"
              >
                <ChevronLeft className="h-4 w-4" />
                {uiT("戻る")}</Button>
            </div>
          )}
          {activeChat?.error && <StatusNote tone="error" className="px-4 pt-3">{uiT(activeChat.error)}</StatusNote>}
          {activeChat?.connection === "starting" && <StatusNote tone="muted" className="px-4 pt-3">{uiT("会話を準備しています…")}</StatusNote>}
          {activeChat && historyPending && (activeChat.history === "error" ? (
            <div className="flex items-center gap-2 px-4 pt-3">
              <StatusNote tone="error">{uiT("会話の内容を読み込めませんでした")}</StatusNote>
              <Button variant="outline" size="sm" onClick={() => retryHistory(activeChat.id)}>{uiT("再試行")}</Button>
            </div>
          ) : (
            <p role="status" className="flex items-center gap-2 px-4 pt-3 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
              {uiT("会話を読み込み中…")}
            </p>
          ))}
          {/* メッセージ一覧 */}
          <ScrollViewport ref={scrollRef} className="@container w-full flex-1 px-4 pt-4 pb-4">
            {/* 起動前の予告は会話の最初に 1 回知らせれば足りるので、会話の先頭に置く。発言を送ると上へ流れ、
                入力欄の上を占め続けない（#3124）。 */}
            {activeChat?.warnings?.map((warning, i) => <PreflightNote key={i} warning={warning} className="mx-auto w-full max-w-3xl pb-1.5" />)}
            {turns.length === 0 && !isThinking && !historyPending && (
              <div className="mx-auto flex w-full max-w-3xl flex-col pt-4">
                <AgentHeading agent={agent} className="px-4 pb-4" />
                {agent === "work" && huskyMentions && projectMentions?.watch && (
                  <MentionWatchBar watch={projectMentions.watch} className="mb-4"
                    onStop={() => huskyMentions.setStopped(projectKey, true)}
                    onResume={() => huskyMentions.setStopped(projectKey, false)}
                    onRetry={() => huskyMentions.retry(projectKey)} />
                )}

                {/* サジェスト（プロンプト）ボタン */}
                <SuggestionSection headingRef={suggestionsHeadingRef} className="grid w-full grid-cols-1 gap-1 pb-4 @md:grid-cols-2">
                  {SUGGESTIONS[agent].map((s, index) => (
                    <li
                      key={s.prompt}
                      className="fade-in slide-in-from-bottom-2 animate-in fill-mode-both duration-200"
                      style={{ animationDelay: `${100 + index * 50}ms` }}
                    >
                      <SkillLaunchButton
                        icon={s.icon ?? Sparkles}
                        title={uiT(s.title)}
                        hint={s.hint ? uiT(s.hint) : undefined}
                        onClick={() => startSuggestion(s)}
                    />
                    </li>
                  ))}
                </SuggestionSection>
                {agent === "work" && (
                  <PluginSuggestionGroups suggestions={pluginSuggestions} onSelect={startSuggestion} />
                )}
              </div>
            )}

            <div className="mx-auto w-full max-w-3xl space-y-3">
              {turns.map((t, ti) => {
                const last = ti === turns.length - 1
                return (
                  <HuskyTurn key={t.id} turn={t} fired={firedActions} onAction={onTurnAction} onShow={onShowBlock}
                    turnRef={last ? turnRef : undefined} anchorRef={last ? anchorRef : undefined}
                    minHeight={last ? turnMinHeight : undefined}
                    launcherActive={last && preparingLaunch} launcherAttachments={last ? launcherAttachments : undefined}
                    footer={last && isThinking && (
                      <ThinkingIndicator activity={activeChat?.activity} retry={activeChat?.retry} startedAt={activeChat?.turnStartedAt} offline={!online} />
                    )} />
                )
              })}

              {isThinking && turns.length === 0 && (
                <ThinkingIndicator activity={activeChat?.activity} retry={activeChat?.retry} startedAt={activeChat?.turnStartedAt} offline={!online} />
              )}
            </div>
          </ScrollViewport>

          {/* 入力欄 */}
          {composer === "stop-only" && (
            <div className="shrink-0 px-4 py-3">
              <div className="mx-auto flex max-w-3xl justify-end">
                <Button variant="outline" onClick={cancel} className="gap-1.5">
                  <Square className="size-3 fill-current" />
                  {uiT("生成を停止")}</Button>
              </div>
            </div>
          )}
          {composer === "chat" && (
            <div className="w-full shrink-0 px-4 py-3">
              <div className="mx-auto max-w-3xl">
                <ChatAttachmentDropZone key={composerAttachmentKey} controls={agent === "work" ? composerAttachments : undefined}>
                  <DraftChatComposer
                    draft={composerText}
                    onSubmit={(text) => sendText(text, undefined, undefined, "composer")}
                    sendableWithoutText={importedSaved.length > 0}
                    placeholder={uiT("メッセージを入力… (Enter で送信)")}
                    busy={isThinking}
                    onStop={cancel}
                    sendDisabled={importUnready}
                    // 先行起動は新しい会話だけ（起動前の予告を先に出す。#3124）。保存済みの会話は
                    // 閲覧やフォーカスでは再開せず、続きを送ったときに初めて起動する（#174 AC-4）。
                    onFocus={() => {
                        if (agent === "work" && activeChat && !activeChat.chatKey && projectKey && !activeChat.recordError && !pendingBinds)
                          void ensureChat(projectKey, activeChat).catch((error) => reportChatError(projectKey, activeChat.id, error))
                      }}
                    onPaste={agent === "work" ? (event) => pasteAttachments(event, composerAttachments.addFiles) : undefined}
                    header={<>
                    {/* 添付チップ（作業支援AI のみ）。右ツリーで選んだパスをプロンプトと一緒に送る。 */}
                    {activeChat?.draft?.attachments && activeChat.draft.attachments.length > 0 && (
                      <SelectedPathChips
                        paths={activeChat.draft.attachments}
                        onRemove={(path) => updateChats((prev) => ({ ...prev, work: prev.work.map((s) => s.id === activeChat?.id && s.draft ? { ...s, draft: { ...s.draft, attachments: s.draft.attachments?.filter((p) => p !== path) } } : s) }))}
                        removeLabel="添付から外す"
                        className="px-3 pt-1 pb-2"
                    />
                    )}
                    {agent === "work" && selectedPaths.length > 0 && (
                      <SelectedPathChips
                        paths={selectedPaths}
                        onRemove={togglePath}
                        removeLabel="添付から外す"
                        className="px-3 pt-1 pb-2"
                    />
                    )}
                    {agent === "work" && <ChatAttachmentChips controls={composerAttachments} />}
                    </>}
                    leading={agent === "work" && <ChatAttachmentPicker controls={composerAttachments} />}
                    trailing={agent === "work" && <ContextMeter usage={activeChat?.contextUsage} />}
                  />
                </ChatAttachmentDropZone>
              </div>
            </div>
          )}
          </>}
        </div>
      </div>
    </div>
  )
}
