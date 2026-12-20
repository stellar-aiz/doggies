import { ScrollViewport } from "@/components/ui/pane"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react"
import { ChevronLeft, FolderTree, HardDrive } from "lucide-react"
import { Button } from "@/components/ui/button"
import { AgentHeading, SuggestionSection } from "@/components/ai-agent/agent-heading"
import { ChatGroup, ChatList, ChatRow } from "@/components/ai-agent/chat-list"
import { groupByStartMonth, monthKey, type MonthGroup } from "@/components/ai-agent/chat-history-groups"
import { ChatComposer } from "@/components/ai-agent/chat-composer"
import { ChatAttachmentChips, ChatAttachmentPicker, SentAttachmentChips, pasteAttachments } from "@/components/ai-agent/chat-attachment-controls"
import { ChatAttachmentDropZone } from "@/components/ai-agent/chat-attachment-drop-zone"
import { SelectedPathChips } from "@/components/ai-agent/selected-path-chips"
import { ReplyFrame, UserBubble, UserTurnRow } from "@/components/ai-agent/chat-turn"
import { ChangeNote, PreflightNote, StatusNote } from "@/components/ai-agent/status-note"
import { ChatDeleteAction } from "@/components/ai-agent/chat-delete-action"
import { ChatDeleteDialog } from "@/components/ai-agent/chat-delete-dialog"
import { ChatForkAction, ChatForkDialog, ChatForkNotice } from "@/components/ai-agent/chat-fork"
import { forkChat, type ChatBackend } from "@/lib/chat-fork"
import { REPO_ROOT } from "@/lib/repoRoot"
import { ProjectFileDoc } from "@/components/ai-agent/project-file-doc"
import { DobermanFreeUpDialog } from "@/components/ai-agent/doberman-free-up-dialog"
import { DobermanIndexes, DobermanOrganizeStatus, DobermanPendingRequests, DobermanKeyContextNotes } from "@/components/ai-agent/doberman-sniff-section"
import { HomeJob, HomeJobs } from "@/components/ai-agent/home-disclosure"
import { ProjectMemorySection } from "@/components/ai-agent/project-memory-section"
import { ThinkingIndicator } from "@/components/ai-agent/thinking-indicator"
import { SkillLaunchButton } from "@/components/ai-agent/skill-launch-button"
import { TurnReply } from "@/components/ai-agent/turn-error-notice"
import { useActiveProject, useSelectedPaths } from "@/components/layout"
import { useChatSurface } from "@/hooks/use-chat-surface"
import { useChatAttachmentDrafts } from "@/hooks/use-chat-attachment-drafts"
import { pendingRequests, useDobermanChat, useSavedTurns, type DobermanTidyStatus } from "@/hooks/useDobermanChat"
import { useOptionalWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { useRegisterViewedWork } from "@/hooks/useCompletionNotifications"
import { useStopOnEscape } from "@/hooks/use-stop-on-escape"
import { jobRunning, type DobermanTurn } from "@/lib/doberman-jobs"
import type { DobermanKeyContextSize } from "@/lib/doberman"
import { basename } from "@/lib/utils"
import { importedPrompt, promptWithAttachments, splitAttachmentPrompt } from "@/lib/chat-attachments"

// Doberman displays conversation snapshots; Rust owns process lifetime.

// Safari/WKWebView の IME 変換確定 Enter 誤送信対策のガード時間（ms）。他ペインと同値。

/** 常時表示する文脈ファイル（0_KeyContext/ 配下。#1109 で確定）。stage 定義の対象ファイル表と対にする。 */
export const CONTEXT_FILES = ["0_KeyContext/charter.md", "0_KeyContext/stakeholders.md"] as const
/** もう有効でない経緯の置き場（#3731）。犬は追記だけで、利用者は手で直せる。字数の合計には含めない。 */
export const HISTORY_FILE = "0_KeyContext/history.md"
/** ホームの文書カード（Issue #329）。呼び名で並べ、ファイル名を添える。表示名は描画のたびに引く（言語の切り替えに追随する）。 */
const CONTEXT_CARDS: { rel: string; label: () => string; counted: boolean }[] = [
  { rel: "0_KeyContext/charter.md", label: () => uiT("仕事の目的と範囲"), counted: true },
  { rel: "0_KeyContext/stakeholders.md", label: () => uiT("関係者"), counted: true },
  { rel: HISTORY_FILE, label: () => uiT("以前の経緯"), counted: false },
]

const COMPOSER_PLACEHOLDER = "ドーベルマンに文脈の更新を依頼… (Enter で送信)"
const historyDate = (at: string) => new Date(at).toLocaleString("ja-JP")

// Snapshots replace turn objects on every delta. Keep unchanged historical
// Markdown out of the streaming render cost by comparing its scalar props.
const DobermanReply = memo(TurnReply)

/** 基本文脈・共有メモリのどちらを書き換えたか（#2583 で 2 行に分けた）。表示の形は共通の ChangeNote。 */
function ContextChangeNote({ label, changed }: { label: string; changed: boolean | null }) {
  useUiTranslation()
  return (
    <ChangeNote
      changed={changed}
      changedText={uiT("{{label}}: ファイルの変更を確認しました", { label: uiT(label) })}
      unchangedText={uiT("{{label}}: ファイルの変更はありません", { label: uiT(label) })}
      unknownText={uiT("{{label}}: 更新の有無を確認できませんでした", { label: uiT(label) })}
    />
  )
}

/**
 * 2 ファイルの合計の字数と、文字数上限（#3677）。会話の最初に犬が受け取る量を見せ、AI の挙動を理解できるようにする。
 * 数えるのは CLI（context-proposal --status・開いたときの判定、#237）。文字数上限を超えたら、開いたときにドーベルマンが整理の案を作り、整備の欄に出す（#3735）。
 * 作らなかったとき（返事済み・自動反映が先だった等）は、新しい会話の最初の返事で整理を提案する。
 */
function KeyContextSize({ size, tidy }: { size: DobermanKeyContextSize; tidy?: DobermanTidyStatus }) {
  useUiTranslation()
  const text = uiT("2 ファイルの合計 {{total}} 字（文字数上限 {{limit}} 字）", { total: size.total.toLocaleString("ja-JP"), limit: size.limit.toLocaleString("ja-JP") })
  return (
    <div className="space-y-0.5">
      <StatusNote tone="muted" role="status">{text}</StatusNote>
      {size.over && <StatusNote tone="caution" role="status">{tidy?.status === 'checking' || tidy?.status === 'proposed'
        ? uiT("文字数上限を超えています（保存はできます）。ドーベルマンの整理の提案は、「確認依頼」から見られます。")
        : uiT("文字数上限を超えています（保存はできます）。新しい会話で依頼すると、ドーベルマンが最初の返事で整理を提案します。")}</StatusNote>}
      {size.unreadable.length > 0 && <StatusNote tone="caution" role="status">{uiT("読めなかったファイル: {{files}}", { files: size.unreadable.join("・") })}</StatusNote>}
    </div>
  )
}

/** 会話一覧の 1 行。startedAt は年月の分類に使う開始日時（先頭ターンの記録日時）で、保存前の会話には無い（#183）。 */
type Row = { key: string; title: string; running: boolean; deletable: boolean; startedAt?: string; saved?: boolean }

/** Conversation identity is independent of the selected project and provider ID. */
export function DobermanPane({ avatarActive = true }: { avatarActive?: boolean }) {
  useUiTranslation()
  const projectDir = useActiveProject()?.path
  const state = useDobermanChat()
  const { jobs, selected, histories, drafts, pending, errors, keyContexts, tidyStatus, refreshHistory, refreshContextStatus, newChat, select } = state
  // 保存済みのダイアログを再描画しても保存通知を繰り返さない。
  const onContextSaved = useCallback(() => {
    if (projectDir) refreshContextStatus(projectDir)
  }, [projectDir, refreshContextStatus])
  const key = projectDir ? selected[projectDir] : undefined
  const keyContext = projectDir ? keyContexts[projectDir] : undefined
  const job = key ? jobs[key] : undefined
  const history = projectDir ? histories[projectDir] : undefined
  const focusRequest = useOptionalWorkspaceFocus()?.focusRequest
  const appliedFocus = useRef(0)
  const saved = history?.data?.conversations.find(c => c.id === key)
  // 保存済みの会話の本文は選んだときだけ読む。揃うまで送らない（#183）。
  const savedBody = useSavedTurns(projectDir, saved)
  // 保存したことのある終了済みの会話を job だけで表示している（一覧が未取得・失敗、または一覧の取得後に始めて終えた）。
  // Rust は終えた会話を時間がたつと手放し、再開すると本文と題名が空になるので、一覧に載って保存済みの本文が揃うまで
  // 再開・送信させない。手元の本文は表示したままにする（#189）。
  const awaitingSaved = !!job && job.connection === 'closed' && !saved && job.turns.some(t => t.result?.history_persisted)
  // 取得済みの一覧に行が無いときだけ、選んだ会話のために一覧を取り直す。未取得・失敗は初回の取得と再試行に任せる。
  const unlisted = awaitingSaved && !!history?.data
  const bodyReady = savedBody.ready && !awaitingSaved
  const thinking = !!job && jobRunning(job)
  const turn = job?.turns.at(-1)
  const working = !!key && !!pending[key]
  const closed = job?.connection === 'closed' || (!!saved && !job)
  // 送信が再開を兼ねる（#188）。止めるのは一覧で再開できないと分かっている会話だけ。
  const notResumable = closed && saved?.resumable === false
  // この端末で元のまま続けられない会話（Issue #383。判定は一覧の fork_reason）。送らず、分岐の操作を出す。
  const forkReason = saved?.fork_reason ?? undefined
  // 送信の準備中（再開を含む）は、前のターンの停止要求に関わらず止められる。
  const canStop = (thinking || working) && !(thinking && turn?.stopRequested)
  const [deleteTarget, setDeleteTarget] = useState<{ key: string; title: string } | null>(null)
  const [forkTarget, setForkTarget] = useState<{ key: string; backend: ChatBackend } | null>(null)
  const [freeUpOpen, setFreeUpOpen] = useState(false)
  // 年月のまとまりの開閉。プロジェクトごとに画面を開いている間だけ覚える。既定は当月と日付不明だけを開く（#183）。
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({})
  // 一括整備が走っているか（到着時の自動整備 #3636 と「今すぐ整備する」の手動、#236）。終わったときのツリーの読み直しに使う（#3258）。
  const patrolRunning = !!projectDir && !!state.autoPatrols[projectDir]
  const { paths: selectedPaths, toggle: togglePath, clear: clearPaths, refreshTree } = useSelectedPaths()
  const wasPatrolling = useRef(false)
  // 整備はファイルを動かし・書くので、終わったら右のツリーを読み直させる（#3258）。
  useEffect(() => {
    if (wasPatrolling.current && !patrolRunning) refreshTree()
    wasPatrolling.current = patrolRunning
  }, [patrolRunning, refreshTree])
  // 退避・削除の後は、ツリーと整備の件数を取り直す（#3258）。
  const afterApply = () => { refreshTree(); if (projectDir) refreshContextStatus(projectDir) }
  const stop = () => { if (working && key) state.cancelPending(key); if (job && thinking) void state.cancel(job) }
  useStopOnEscape(
    avatarActive && canStop && !deleteTarget,
    stop,
    `${projectDir ?? ""}:${key ?? ""}:${turn?.turnKey ?? ""}`,
  )
  const conversationKey = `${projectDir ?? ''}:${key ?? ''}`
  const { scrollRef, homeRef, anchorRef, turnRef, turnMinHeight, beginTurn } = useChatSurface({ anchor: 'turn-start', conversationKey })
  const previousConversation = useRef<string | undefined>(undefined)
  const previousTurn = useRef<string | undefined>(undefined)
  const submittedConversation = useRef<string | undefined>(undefined)
  // 再開を待つ間に会話を切り替えたかを、送れた時点で確かめる（#188）。
  const viewedConversation = useRef(conversationKey)
  useEffect(() => { viewedConversation.current = conversationKey }, [conversationKey])
  const turns = useMemo(() => {
    const result = new Map<string, DobermanTurn>()
    for (const item of savedBody.turns ?? []) result.set(item.run_id, {
      turnKey: item.run_id, prompt: item.prompt, text: item.reply,
      startedAt: Date.parse(item.at), receivedAt: 0, sent: true, stopRequested: false,
      status: (item.outcome ?? 'completed') as DobermanTurn['status'],
      result: { history_persisted: true, key_context_changed: item.key_context_changed, memory_changed: item.memory_changed },
    })
    for (const item of job?.turns ?? []) result.set(item.turnKey, item)
    // An unjournaled interrupted turn may exist only in the supervisor.
    // Order by time after merging, so it cannot appear after a resumed reply.
    return [...result.values()].filter(t => t.status !== 'not_sent').sort((a, b) => a.startedAt - b.startedAt)
  }, [savedBody.turns, job?.turns])
  const latestTurnKey = turns.at(-1)?.turnKey
  // 会話を始めたら会話だけを出し、文書・記憶・依頼・整備はホームに置く（#3114, #3384）。
  // 送信準備中も含めるので、送った瞬間に切り替わる。準備が失敗してターンが無ければ戻る。
  const conversing = turns.length > 0 || thinking || working
  // ホームを開いているか。会話中と保存済みの会話には「戻る」を出し、それ以外がホーム（#3384, #3435）。
  const atHome = !conversing && !saved
  // 見ている作業はホームか会話か。整備の通知はホームを見ているときだけ取り下げる（#3435）。
  useRegisterViewedWork(projectDir && avatarActive && key ? {
    projectPath: projectDir, agent: 'plan', target: atHome ? { kind: 'home' } : { kind: 'thread', chatId: key },
  } : null)
  useEffect(() => {
    if (previousConversation.current !== conversationKey) {
      previousConversation.current = conversationKey
      previousTurn.current = latestTurnKey
      submittedConversation.current = undefined
    } else if (latestTurnKey && previousTurn.current !== latestTurnKey) {
      previousTurn.current = latestTurnKey
      if (submittedConversation.current === conversationKey) beginTurn()
      submittedConversation.current = undefined
    }
  }, [conversationKey, latestTurnKey, beginTurn])
  useEffect(() => {
    if (!projectDir || !avatarActive) return
    // 一覧は案件ごとに最初の表示で 1 回だけ取る（#189）。整備の件数は表示では数え直さず、案件に着いたときや整備・保存・
    // 提案への返事など、件数が変わりうる操作が取り直した結果を出す（#221）。
    refreshHistory(projectDir, 'first')
  }, [projectDir, avatarActive, refreshHistory])
  // 選んだ会話が一覧に無いと分かったときに 1 回だけ取る。取り直しても載らない会話で、タブを戻すたびに取らない。
  useEffect(() => {
    if (projectDir && unlisted) refreshHistory(projectDir, 'unlisted')
  }, [projectDir, key, unlisted, refreshHistory])
  useEffect(() => {
    if (projectDir && !selected[projectDir]) newChat(projectDir)
  }, [projectDir, selected, newChat])
  // Apply navigation after the initial empty conversation is created for a new project.
  useEffect(() => {
    if (!projectDir || !avatarActive || !focusRequest || focusRequest.agent !== 'plan' ||
        focusRequest.projectPath !== projectDir || focusRequest.nonce === appliedFocus.current) return
    // ホームへの要求はその場で 1 回だけ適用する。保留すると、後で選んだ会話からホームへ引き戻してしまう。
    // すでにホームなら何も変えず、入力中の下書きを残す（#3435）。
    if (focusRequest.target.kind === 'home') {
      appliedFocus.current = focusRequest.nonce
      if (!atHome) newChat(projectDir)
      return
    }
    if (focusRequest.target.kind !== 'thread') return
    const chatKey = focusRequest.target.chatId
    const exists = jobs[chatKey]?.projectDir === projectDir || history?.data?.conversations.some(c => c.id === chatKey)
    if (exists) {
      appliedFocus.current = focusRequest.nonce
      select(projectDir, chatKey)
    } else if (history?.data) {
      appliedFocus.current = focusRequest.nonce
    }
  }, [projectDir, avatarActive, focusRequest, jobs, history, select, atHome, newChat])
  // Renderer latency is measured against the supervisor receipt timestamp.
  useEffect(() => {
    if (!turn?.receivedAt) return
    const frame = requestAnimationFrame(() => {
      performance.measure('doberman-receive-to-paint', { start: Math.max(0, turn.receivedAt - performance.timeOrigin), end: performance.now(), detail: { turnKey: turn.turnKey } })
    })
    return () => cancelAnimationFrame(frame)
  }, [turn?.receivedAt, turn?.turnKey])
  const input = key ? drafts[key] ?? '' : ''
  // 添付の下書きは project と会話ごとに分ける（#3357）。
  const attachmentKey = `${projectDir ?? ''}::${key ?? ''}`
  const attachmentDrafts = useChatAttachmentDrafts(projectDir, !!projectDir && !!key)
  const attachments = attachmentDrafts.controls(attachmentKey)
  const savedAttachments = attachments.entries.flatMap(entry => entry.saved ? [entry.saved] : [])
  // 定型の依頼（更新案・再検討）はここから送る。右ツリーの選択も添付も混ぜない（#3357）。
  const submit = (text: string, reviewMinutes = false, preserveDraft = false, onSent?: () => void) => {
    if (projectDir && key && text.trim() && !thinking && !working && !notResumable && !forkReason && bodyReady) {
      submittedConversation.current = conversationKey
      void state.send(projectDir, key, text.trim(), reviewMinutes, preserveDraft, onSent)
    }
  }
  // 入力欄からの送信だけが右ツリーの選択と取り込んだ添付を依頼文に組み込む。消すのは実際に送れたとき。
  const submitComposer = () => {
    if (attachments.unready || (!input.trim() && savedAttachments.length === 0)) return
    const prompt = savedAttachments.length > 0 ? importedPrompt(input, selectedPaths, savedAttachments) : promptWithAttachments(input.trim(), selectedPaths)
    const from = conversationKey
    submit(prompt, false, false, () => {
      // 右ツリーの選択は会話ごとではないので、切り替えた先で選び直した分は消さない（#188）。
      if (selectedPaths.length > 0 && viewedConversation.current === from) clearPaths()
      attachmentDrafts.release(attachmentKey, { attached: savedAttachments })
    })
  }
  // 一覧に載るのは会話の鍵を持つ記録だけ（#180。旧形式は CLI が外す）なので、保存済みの会話は削除できる。
  // 返答の差分のたびに描き直すので、行と年月のまとまりは元の値が変わったときだけ作り直す（#183）。
  const conversations = history?.data?.conversations
  const tidy = projectDir ? tidyStatus?.[projectDir] : undefined
  const now = new Date()
  const currentMonth = monthKey(now.getFullYear(), now.getMonth() + 1)
  const { waiting, pinned, historyGroups } = useMemo(() => {
    const rows = new Map<string, Row>((conversations ?? []).map(c => [c.id, { key: c.id, title: c.title, running: false, deletable: true, startedAt: c.started_at, saved: true }]))
    for (const current of Object.values(jobs).filter(j => j.projectDir === projectDir)) rows.set(current.chatKey, { ...rows.get(current.chatKey), key: current.chatKey, title: current.title || rows.get(current.chatKey)?.title || (current.turns[0] && splitAttachmentPrompt(current.turns[0].prompt).text) || uiT('新しい会話'), running: jobRunning(current), deletable: true })
    // 送信準備中で job がまだ無い会話も一覧に残し、戻った後でも開き直せるようにする（#3384）。
    for (const [pendingKey, dir] of Object.entries(pending)) if (dir === projectDir && !rows.has(pendingKey)) rows.set(pendingKey, { key: pendingKey, title: uiT('会話を準備中…'), running: true, deletable: false })
    if (key && !rows.has(key)) rows.set(key, { key, title: uiT('新しい会話'), running: false, deletable: false })
    // 実行中・返事待ち（整理の提案）・保存前の会話は、年月にかかわらず上に 1 度だけ出す。状態が解けたら開始月へ戻る。
    const waiting = new Set(pendingRequests(tidy).map(request => request.chatKey))
    const pinned: Row[] = []
    const rest: Row[] = []
    for (const row of rows.values()) (row.running || !!pending[row.key] || waiting.has(row.key) || !row.startedAt ? pinned : rest).push(row)
    const [year, month] = currentMonth.split("-").map(Number)
    return { waiting, pinned, historyGroups: groupByStartMonth(rest, row => row.startedAt ?? "", new Date(year, month - 1, 1)) }
  }, [conversations, jobs, pending, key, projectDir, tidy, currentMonth])
  const groupKey = (group: string) => `${projectDir ?? ""}::${group}`
  // 畳んだまとまりの行は作らない（開いたときだけ描く）。
  const groupProps = (group: string) => {
    const open = openGroups[groupKey(group)] ?? (group === currentMonth || group === "unknown")
    return { open, onOpenChange: (next: boolean) => setOpenGroups(prev => ({ ...prev, [groupKey(group)]: next })) }
  }
  const deleteDisabledReason = (row: { key: string; running: boolean }) => {
    const connection = jobs[row.key]?.connection
    return row.running || pending[row.key] || connection === 'starting' || connection === 'closing' ? '実行中の会話は削除できません' : null
  }
  // 分岐（Issue #383）は保存済みの会話だけ。実行中は元の会話の鍵が取れないので止める（理由は削除と同じ条件）。
  const requestFork = (chatKey: string) => {
    const row = conversations?.find(c => c.id === chatKey)
    if (row && !deleteDisabledReason({ key: chatKey, running: !!jobs[chatKey] && jobRunning(jobs[chatKey]) }))
      setForkTarget({ key: chatKey, backend: row.backend ?? 'claude' })
  }
  const chatRow = (row: Row) => {
    const deleteAction = { disabledReason: deleteDisabledReason(row), onSelect: () => setDeleteTarget({ key: row.key, title: row.title }) }
    const forkDisabled = deleteDisabledReason(row) && '実行中の会話からは新しく始められません'
    return <ChatRow key={row.key} title={row.title} selected={row.key === key} running={row.running}
      statusLabel={waiting.has(row.key) ? uiT("返事待ち") : undefined}
      onSelect={() => projectDir && select(projectDir, row.key)}
      menu={row.deletable ? { items: Item => <>
        {row.saved && <ChatForkAction Item={Item} disabledReason={forkDisabled} onSelect={() => requestFork(row.key)} />}
        <ChatDeleteAction Item={Item} {...deleteAction} />
      </> } : undefined} />
  }
  const monthGroup = (month: MonthGroup<Row>, nested = false) => {
    const props = groupProps(month.key)
    return <ChatGroup key={month.key} nested={nested} label={uiT("{{year}}年{{month}}月", { year: month.year, month: month.month })} count={month.items.length} {...props}>
      {props.open && month.items.map(chatRow)}
    </ChatGroup>
  }
  return <div className="flex h-full min-h-0 w-full">
    {deleteTarget && projectDir && <ChatDeleteDialog targetId={`${projectDir}::doberman::${deleteTarget.key}`} targetTitle={deleteTarget.title}
      onClose={() => setDeleteTarget(null)}
      onConfirm={async () => {
        if (!await state.remove(projectDir, deleteTarget.key)) throw new Error('delete failed')
        attachmentDrafts.discard(k => k === `${projectDir}::${deleteTarget.key}`)
      }} />}
    {/* fork-chat で会話を作り、一覧を取り直してその会話を開く。依頼は送らない（Issue #383）。 */}
    {forkTarget && projectDir && <ChatForkDialog key={`${projectDir}::doberman::${forkTarget.key}`} defaultBackend={forkTarget.backend}
      onClose={() => setForkTarget(null)}
      onConfirm={async (backend) => {
        const created = await forkChat({ repoRoot: REPO_ROOT, projectDir, dog: 'doberman', source: forkTarget.key, backend })
        refreshHistory(projectDir)
        select(projectDir, created)
      }} />}
    {freeUpOpen && projectDir && <DobermanFreeUpDialog key={projectDir} projectDir={projectDir} onClose={() => setFreeUpOpen(false)} onApplied={afterApply} />}
    {/* 閉じている間は一覧を描かず、開き直す帯だけを残す。決めるのは PaneFrame（Issue #354） */}
    <ChatList createLabel={uiT('新しい会話')} createDisabled={!projectDir} onCreate={() => projectDir && newChat(projectDir)}
      toggleTitle={uiT('会話一覧を閉じる')} navLabel={uiT('会話履歴')}>
      {history?.loading && <p>{uiT('履歴を読み込み中…')}</p>}
      {history?.error && <p role="alert">{history.error}<Button onClick={() => projectDir && refreshHistory(projectDir)}>{uiT('再試行')}</Button></p>}
      {!!history?.data?.invalid.length && <p role="status">{uiT('一部の記録を読み込めませんでした')} ({history.data.invalid.length})</p>}
      {pinned.map(chatRow)}
      {historyGroups.map(group => group.kind === "year" ? (
        <ChatGroup key={group.key} label={uiT("{{year}}年", { year: group.year })} count={group.count} {...groupProps(group.key)}>
          {groupProps(group.key).open && group.months.map(month => monthGroup(month, true))}
        </ChatGroup>
      ) : group.kind === "month" ? monthGroup(group) : (
        <ChatGroup key={group.key} label={uiT("日付不明")} count={group.items.length} {...groupProps(group.key)}>
          {groupProps(group.key).open && group.items.map(chatRow)}
        </ChatGroup>
      ))}
    </ChatList>
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      {/* 会話からホームへ戻る。実行中の会話は止めず、一覧から開き直せる（#3384）。 */}
      {projectDir && !atHome && <div className="shrink-0 px-4 pt-3">
        <Button variant="ghost" size="sm" onClick={() => newChat(projectDir)} className="gap-1 px-2 text-xs text-muted-foreground">
          <ChevronLeft className="h-4 w-4" />
          {uiT("戻る")}</Button>
      </div>}
      {/* ホームでは確認依頼と操作を先頭から見せ、会話だけ末尾に追従する。 */}
      <ScrollViewport ref={atHome ? homeRef : scrollRef} className="min-h-0 flex-1 px-4 py-4"><div className="mx-auto flex w-full max-w-3xl flex-col gap-4">
        {/* 予告は会話の先頭に置き、会話と一緒に流す。入力欄の上を占め続けない（#3124）。 */}
        {!!job?.warnings?.length && <div className="space-y-1">
          {job.warnings.map((warning, index) => <PreflightNote key={`${warning.key}-${index}`} warning={warning} />)}
        </div>}
        <div hidden={conversing}><AgentHeading agent="plan" /></div>
        {!projectDir && <p>{uiT('左のサイドバーからプロジェクトを選択すると開始できます。')}</p>}
        {saved && <p className="text-xs text-muted-foreground">{historyDate(saved.at)} · {saved.author ?? uiT('記録者不明')}</p>}
        {saved && savedBody.loading && <StatusNote tone="muted" role="status">{uiT('会話を読み込み中…')}</StatusNote>}
        {saved && savedBody.error && !savedBody.loading && <div role="alert" className="space-y-1">
          <StatusNote tone="error">{uiT('会話履歴を読み込めませんでした')}: {savedBody.error}</StatusNote>
          <Button size="sm" variant="outline" onClick={savedBody.retry}>{uiT('再試行')}</Button>
        </div>}
        {unlisted && !history?.loading && !history?.error && <div role="alert" className="space-y-1">
          <StatusNote tone="error">{uiT('保存済みの会話の一覧にこの会話が見つかりません。過去の本文を確かめるまで、再開・送信できません')}</StatusNote>
          <Button size="sm" variant="outline" onClick={() => projectDir && refreshHistory(projectDir, 'unlisted')}>{uiT('再試行')}</Button>
        </div>}
        {saved && savedBody.incomplete && !savedBody.error && <div role="alert" className="space-y-1">
          <StatusNote tone="error">{uiT('会話履歴の一部を読み込めませんでした。再試行で読み直すまで、続けて送れません')}</StatusNote>
          <Button size="sm" variant="outline" onClick={savedBody.retry}>{uiT('再試行')}</Button>
        </div>}
        {/* ホームは hidden で隠すだけにする。外すと開いている文書・記憶のダイアログが閉じて未保存の編集が消える。 */}
        {projectDir && <HomeJobs key={projectDir} hidden={conversing} lead={<DobermanPendingRequests projectDir={projectDir} />}>
          <HomeJob title={uiT("鍵となる文脈を最新にする")} intro={uiT("会話のたびに AI が最初に読む文書です。ここが古いと、どの犬の答えもずれます。")}>
            <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,13rem),1fr))] gap-2">
              {CONTEXT_CARDS.map(({ rel, label, counted }) => <ProjectFileDoc key={rel} projectDir={projectDir} relPath={rel} filename={label()} caption={basename(rel)} reloadKey={thinking} missingAsEmpty
                onSaved={counted ? onContextSaved : undefined} />)}
              {/* 記憶も文書と同列の文脈なので、同じ並びの 4 枚目に置く（Issue #361）。 */}
              <ProjectMemorySection projectDir={projectDir} reloadKey={thinking} />
            </div>
            {keyContext && <KeyContextSize size={keyContext} tidy={tidyStatus?.[projectDir]} />}
            <DobermanKeyContextNotes projectDir={projectDir} />
          </HomeJob>
          <HomeJob title={uiT("フォルダを整える")} intro={uiT("議事録・作業・データを決まった場所にしまい、タグを補います。")}>
            <DobermanOrganizeStatus projectDir={projectDir} />
            {!thinking && !closed && <SuggestionSection showHeading={false}>
              <li><SkillLaunchButton className="min-h-9 gap-0 px-0 py-1" icon={FolderTree} title={uiT("フォルダの整理のしかたを決める")} hint={uiT("議事録・データ・作業をどこにしまうか、ドーベルマンと相談します")} onClick={() => submit(uiT("フォルダの整理のしかたを相談したい。まず、どのフォルダを変えたいか聞いて。"), false, true)} /></li>
            </SuggestionSection>}
          </HomeJob>
          <HomeJob title={uiT("索引を作る")} intro={uiT("どこに何があるかの一覧です。整備のたびにドーベルマンが作り直し、AI はここから資料を探します。")}>
            <DobermanIndexes projectDir={projectDir} />
          </HomeJob>
          <HomeJob title={uiT("容量を空ける")} intro={uiT("選んだものだけを削除します。最初は何も選ばれていません。")}>
            {!thinking && !closed && <SuggestionSection showHeading={false}>
              <li><SkillLaunchButton className="min-h-9 gap-0 px-0 py-1" icon={HardDrive} title={uiT("容量を減らす")} hint={uiT("消してよい録音や古い実行ログを選んで削除します")} onClick={() => setFreeUpOpen(true)} /></li>
            </SuggestionSection>}
          </HomeJob>
        </HomeJobs>}
        {turns.map(item => { const sent = splitAttachmentPrompt(item.prompt); return <div ref={item.turnKey === latestTurnKey ? turnRef : undefined}
          style={item.turnKey === latestTurnKey && turnMinHeight !== undefined ? { minHeight: turnMinHeight } : undefined}
          key={item.turnKey} data-turn-key={item.turnKey} className="space-y-3">
          <UserTurnRow anchorRef={item.turnKey === latestTurnKey ? anchorRef : undefined}><UserBubble above={sent.paths.length > 0 && <SentAttachmentChips paths={sent.paths} />}>{sent.text}</UserBubble></UserTurnRow>
          <ReplyFrame className="space-y-2" aria-live="off">
            {item.text && <DobermanReply text={item.text} isError={false} projectDir={projectDir!} />}
            {item.status === 'stopped' && <StatusNote tone="muted" role="status">{uiT('停止しました。途中の回答を保持しています。')}</StatusNote>}
            {(item.status === 'failed' || item.status === 'unconfirmed') && <StatusNote tone="error">{item.result?.reason === 'provider_rate_limited'
              // 提供元の再試行が HTTP 429 で尽きた（#32）。待てば通りうるので、次にすることを示す。
              ? uiT('提供元が混み合っています。少し待ってから、同じ返事をもう一度送ってください。')
              : <>{uiT('完了を確認できません。依頼は自動再送されません。')} {item.result?.reason}</>}</StatusNote>}
            {item.result?.history_persisted === false && <StatusNote tone="error">{uiT('この回答の履歴を保存できませんでした。')}</StatusNote>}
            {item.result?.history_persisted === true && <StatusNote tone="muted">{uiT('履歴に保存済み')}</StatusNote>}
            {item.result && <><ContextChangeNote label="基本文脈" changed={item.result.key_context_changed ?? null} /><ContextChangeNote label="共有メモリ" changed={item.result.memory_changed ?? null} /></>}
          </ReplyFrame>
          {thinking && item.turnKey === latestTurnKey && <ThinkingIndicator activity={turn?.stopRequested ? uiT('停止中…') : turn?.activity?.input_hint || turn?.activity?.tool} startedAt={turn?.startedAt} />}
        </div> })}
        {thinking && turns.length === 0 && <ThinkingIndicator activity={turn?.stopRequested ? uiT('停止中…') : turn?.activity?.input_hint || turn?.activity?.tool} startedAt={turn?.startedAt} />}
        {(job?.connection === 'starting' || (working && (!job || closed))) && <StatusNote tone="muted" role="status">{uiT('会話を準備中…')}</StatusNote>}
        {job?.connection === 'closing' && <StatusNote tone="muted" role="status">{uiT('会話の終了を確認中…')}</StatusNote>}
        {(job?.error || (key && errors[key]) || errors.transport) && <StatusNote tone="error">{job?.error || (key && errors[key]) || errors.transport}</StatusNote>}
        {notResumable && <p role="alert">{uiT('この会話を再開できません')}: {saved.resume_reason}</p>}
      </div></ScrollViewport>
      <div className="shrink-0 border-t px-4 py-3">
        {/* 元のまま続けられない会話は、入力欄の代わりに分岐の操作を出す（Issue #383） */}
        {forkReason && key ? <ChatForkNotice reason={forkReason} backend={saved?.backend}
          disabled={!!deleteDisabledReason({ key, running: thinking })} onFork={() => requestFork(key)} /> :
        <div className="mx-auto max-w-3xl">
        <ChatAttachmentDropZone key={attachmentKey} controls={projectDir && key ? attachments : undefined}>
        <ChatComposer value={input} onValueChange={v => key && state.setDraft(key, v)} onSubmit={submitComposer} placeholder={uiT(COMPOSER_PLACEHOLDER)} disabled={!projectDir}
          busy={thinking || working} stopDisabled={!canStop}
          onStop={stop}
          onPaste={event => pasteAttachments(event, attachments.addFiles)}
          header={<>
            {selectedPaths.length > 0 && <SelectedPathChips paths={selectedPaths} onRemove={togglePath} removeLabel="添付から外す" className="px-3 pt-1 pb-2" />}
            <ChatAttachmentChips controls={attachments} />
          </>}
          leading={<ChatAttachmentPicker controls={attachments} />}
          sendDisabled={(!input.trim() && savedAttachments.length === 0) || attachments.unready || !projectDir || working || notResumable || !bodyReady || (!closed && job?.canSend === false) || job?.connection === 'closing'} />
        </ChatAttachmentDropZone>
      </div>}</div>
    </div>
  </div>
}
