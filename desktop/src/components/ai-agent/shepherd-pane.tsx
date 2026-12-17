import { usePaneLayout, usePaneAvailability } from "@/hooks/pane-layout-provider"
import { PaneFrame, PaneViewport, PaneToggle, ScrollViewport } from "@/components/ui/pane"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, uiMessage, type UiMessage } from "@/lib/ui-message"
import type { AudioCaptureTarget } from "@/lib/doggies"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import {
  AlertTriangle,
  ArrowLeft,
  BookOpen,
  CheckCircle2,
  ChevronRight,
  ClipboardList,
  FileClock,
  FileText,
  FileUp,
  Folder,
  FolderOpen,
  Languages,
  Link2,
  Loader2,
  MessagesSquare,
  Mic,
  MonitorSpeaker,
  RefreshCw,
  Sparkles,
  Square,
  X,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { ProjectFileDoc, ReadOnlyMarkdownCard } from "@/components/ai-agent/project-file-doc"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { ShepherdLiveChat } from "@/components/ai-agent/shepherd-live-chat"
import { MinutesCorrectChat } from "@/components/ai-agent/minutes-correct-chat"
import { useSelectedMinutes } from "@/hooks/use-selected-minutes"
import { useStopOnEscape } from "@/hooks/use-stop-on-escape"
import { AGENT_DOG, AGENT_LABEL } from "@/components/ai-agent/agents"
import { AgentAvatarImage } from "@/components/ai-agent/agent-avatar-image"
import { ModelBadge } from "@/components/ai-agent/model-badge"
import { SkillLaunchButton } from "@/components/ai-agent/skill-launch-button"
import { useActiveProject, useSelectedPaths } from "@/components/layout"
import { useSetupState } from "@/hooks/useSetupState"
import { shepherdSetupPhase } from "@/lib/setup"
import {
  runShepherdLead,
  listRecordings,
  DEFAULT_SHEPHERD_LANGUAGE,
  type Recording,
  type ShepherdLanguage,
} from "@/lib/shepherd"
import { listMinutes, type MinutesEntry } from "@/lib/project-files"
import { isSupportedMeetingUrl } from "@/lib/meeting-url"
import { MINUTES_ROOT } from "@/lib/project-paths"
import { useMinutesTree, type MinutesDirState } from "@/hooks/use-minutes-tree"
import { recordingHasMinutes } from "@/lib/recording-result"
import { useListenSession, type ListenSession, type StartListenOptions, type PostMeetingStepWarning } from "@/hooks/useListenSession"
import { recordAppDiagnostic } from "@/lib/app-log"
import { useMinutesJob, type ChatMinutesRun } from "@/hooks/useMinutesJob"
import { usePostMeetingExtras, type PostMeetingExtras } from "@/hooks/usePostMeetingExtras"
import { useRegisterAgentRuns, type AgentRunInput } from "@/hooks/useAgentRuns"
import { useRegisterViewedWork } from "@/hooks/useCompletionNotifications"
import { useOptionalWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { REPO_ROOT } from "@/lib/repoRoot"
import { basename, cn, minutesFileName, minutesRelPathIn } from "@/lib/utils"
import { Notice } from "@/components/ai-agent/notice"
import { ChatMinutesReport } from "@/components/ai-agent/chat-minutes-report"
import { canFetchConversations, listConnectors } from "@/lib/connectors"
import { ShepherdTranscriptionSetting } from "@/components/ai-agent/shepherd-transcription-setting"
import { MentionList, MentionPendingLine, MentionReview, MentionReviewDialog, MentionWatchBar } from "@/components/ai-agent/react-mentions"
import { useReactMentions } from "@/hooks/useReactMentions"

// シェパードの中央ペイン（#1045）。チャットではなく「会議コックピット」の 3 状態表示:
//   standby（会議前: Listen 即起動 / URL + Join / lead / 過去の議事録）
//   live   （会議中: 録音の状態 + 助言タイムライン + 終了ボタン。会議中の文字起こしは無い。#3185）
//   post   （会議後: 議事録生成の進捗 → 生成された議事録の表示）
// 会議セッションの実体（listen プロセス・wire イベントの解釈）は ListenSessionProvider が
// projectDir 単位で持ち（#1212）、ペインはアクティブプロジェクトのセッションを描画するだけ。
// これにより listen 中に別プロジェクトへ切り替えると standby（議事録閲覧）が出て、戻れば
// live に復帰する。panel（ai-agent-panel）と同じく page 相当のコントローラとして lib の
// 一覧系 I/O（listMinutes / listRecordings。左の議事録一覧は useMinutesTree）を呼ぶ（生の tauri API は lib/shepherd.ts に閉じる）。
// 編集できる .md の**本文**はここでは持たない。所有者は useProjectFile 1 つで、契約は
// architecture-contract.test.ts が機械検査する（#1918 / #1919）。

/**
 * 左の議事録一覧の 1 階層（#3636）。その階層の議事録（新しい順）→ 下位フォルダ（新しい順）の順に並べる。
 * 直下に残っている議事録は整理前の最新分なので先に出す。フォルダは開いたときに直下だけを読む。
 */
function MinutesRailDir({ tree, relPath, selectedRelPath, onOpen, depth = 0 }: {
  tree: { dirs: Map<string, MinutesDirState>; isOpen: (rel: string) => boolean; toggle: (rel: string) => void }
  relPath: string
  selectedRelPath?: string
  onOpen: (entry: MinutesEntry) => void
  depth?: number
}) {
  useUiTranslation()
  const listed = tree.dirs.get(relPath)
  const indent = { paddingLeft: `${0.5 + depth * 0.75}rem` }
  if (!listed) {
    return (
      <p className="flex items-center gap-2 px-2 py-2 text-xs text-muted-foreground" style={indent}>
        <Loader2 className="size-3.5 animate-spin" />
        {uiT("読み込み中…")}</p>
    )
  }
  if (listed.status === "error") {
    return <p className="px-2 py-2 text-xs text-destructive" style={indent}>{listed.message}</p>
  }
  const empty = listed.status === "missing" || (listed.folders.length === 0 && listed.minutes.length === 0)
  if (empty) {
    return depth === 0 ? (
      <p className="px-2 py-2 text-xs text-muted-foreground">
        {uiT("議事録はまだありません。会議を終了すると 1_Communication/Minutes/ に生成されます。")}</p>
    ) : (
      <p className="px-2 py-1 text-xs text-muted-foreground" style={indent}>{uiT("（空）")}</p>
    )
  }
  return (
    <>
      {listed.minutes.map((entry) => (
        <button
          key={entry.relPath}
          type="button"
          onClick={() => onOpen(entry)}
          className={cn(
            "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-xs",
            selectedRelPath === entry.relPath
              ? "bg-accent font-medium text-foreground"
              : "text-muted-foreground hover:bg-accent/50"
          )}
          style={indent}
          title={entry.name}
        >
          <FileText className="h-4 w-4 shrink-0 opacity-70" />
          <span className="truncate">{entry.name}</span>
        </button>
      ))}
      {listed.folders.map((folder) => {
        const open = tree.isOpen(folder)
        const name = folder.slice(folder.lastIndexOf("/") + 1)
        return (
          <div key={folder}>
            <button
              type="button"
              onClick={() => tree.toggle(folder)}
              aria-expanded={open}
              className="flex w-full items-center gap-1 rounded-md px-2 py-2 text-left text-xs text-muted-foreground hover:bg-accent/50"
              style={indent}
              title={name}
            >
              <ChevronRight className={cn("h-3.5 w-3.5 shrink-0 transition-transform", open && "rotate-90")} />
              {open ? <FolderOpen className="h-4 w-4 shrink-0 opacity-70" /> : <Folder className="h-4 w-4 shrink-0 opacity-70" />}
              <span className="truncate">{name}</span>
            </button>
            {open && <MinutesRailDir tree={tree} relPath={folder} selectedRelPath={selectedRelPath} onOpen={onOpen} depth={depth + 1} />}
          </div>
        )
      })}
    </>
  )
}

// shepherd ingest（#1294）が受け付ける拡張子。CLI 側（recordings.py の
// _INGEST_TEXT_EXTS / _INGEST_AUDIO_EXTS）が正で、ここは実行ボタン活性化の事前判定に使う鏡。
// 音声が .wav だけなのは #1557（ローカル STT が無変換で読める形式に絞った）。
const IMPORT_EXTS = [".txt", ".md", ".vtt", ".srt", ".wav"]

// 音源名 → 利用者向けの名前。Core の AUDIO_SOURCE_LABELS（domain/shepherd/events.py）と同じ語に揃える。
const AUDIO_SOURCE_LABELS: Record<string, string> = { onsite: 'マイク', remote: 'PC音声', meeting: '会議音声' }
const audioSourceLabel = (source: string) => AUDIO_SOURCE_LABELS[source] ?? '会議音声'

// 会議中画面の音源インジケータ（#2601）。Core は音源ごとに約 1 秒おきに active|silent を送るので、
// active は最新報告から 2 秒以内だけ光らせ、5 秒超の無報告は途切れとして扱う。
const AUDIO_ACTIVE_MS = 2000
const AUDIO_STALL_MS = 5000
type AudioIndicatorState = 'active' | 'silent' | 'waiting' | 'stalled' | 'missing' | 'failed'
const WARNING_TONE = 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400'
const AUDIO_INDICATOR: Record<AudioIndicatorState, { label: string; tone: string }> = {
  active: { label: '入力あり', tone: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400' },
  silent: { label: '静か', tone: 'bg-muted text-muted-foreground' },
  waiting: { label: '入力待ち', tone: WARNING_TONE },
  stalled: { label: '入力が途切れています', tone: WARNING_TONE },
  // マイクに音があるのに PC 音声が届かない（remote_audio_missing、#45）。下に直し方の案内を出す。
  missing: { label: '届いていません', tone: WARNING_TONE },
  failed: { label: '取得失敗', tone: 'border-destructive/40 bg-destructive/5 text-destructive' },
}

// PC 音声で録っている対象の表示名（#45）。process は出力先によらずすべてのアプリの音を録る。
function audioTargetLabel(target: AudioCaptureTarget): string {
  return target.mode === 'process' ? uiT('すべてのアプリ') : (target.name ?? uiT('Windows の既定の出力先'))
}

// 音が届いていないときの案内（#45）。機器 1 台を録っているなら出力先の食い違いが第一の疑い。
// 文言は Core の remote_audio_missing_message（domain/shepherd/events.py）と同じ内容に揃える。
function audioMissingMessage(target: AudioCaptureTarget): UiMessage {
  return target.mode === 'device'
    ? uiMessage("PC音声が届いていません。会議アプリのスピーカーと Windows の出力先（{{value0}}）が違う可能性があります。Teams の設定 → デバイス → スピーカーを {{value0}} にそろえてください", { value0: audioTargetLabel(target) })
    : uiMessage("PC音声が届いていません。会議アプリの音が出ているか（ミュート・音量）を確認してください")
}

function audioIndicatorState(state: string, lastInput: number | undefined, now: number): AudioIndicatorState {
  if (state === 'failed') return 'failed'
  // 届いていない間は報告も来ないので、「途切れ」に変えない（#45）。入力が届けば状態ごと上書きされる。
  if (state === 'missing') return 'missing'
  if (lastInput !== undefined && now - lastInput > AUDIO_STALL_MS) return 'stalled'
  if (state === 'active') return lastInput !== undefined && now - lastInput <= AUDIO_ACTIVE_MS ? 'active' : 'silent'
  return state === 'silent' ? 'silent' : 'waiting'
}

// 聴取言語（`--lang`）の選択肢（#1732）。値は CLI の SUPPORTED_LANGUAGES に一致する。
const LANGUAGE_OPTIONS: { value: ShepherdLanguage; label: string; hint: string }[] = [
  { value: "ja", label: "日本語", hint: "日本語の音声を文字起こしします" },
  { value: "en", label: "English", hint: "英語の音声を文字起こしします" },
]

function isImportableFile(path: string): boolean {
  const lower = path.toLowerCase()
  return IMPORT_EXTS.some((ext) => lower.endsWith(ext))
}

// session_ts（`YYYYMMDD-HHMMSS`）を左レール表示用の `MM/DD HH:MM` に整形する。
// 想定外の形式はそのまま返す（録音の同定は sessionTs 生値でも足りる）。
function formatSessionTs(sessionTs: string): string {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})$/.exec(sessionTs)
  if (!m) return sessionTs
  const [, , mm, dd, hh, min] = m
  return `${mm}/${dd} ${hh}:${min}`
}

// 会議経過時間。wire に依存しないローカル 1 秒タイマーで刻む（#1036 と同型）。
function ElapsedClock({ startedAt }: { startedAt: number | null }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (startedAt == null) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [startedAt])
  if (startedAt == null) return null
  const elapsed = Math.max(0, Math.floor((now - startedAt) / 1000))
  const h = Math.floor(elapsed / 3600)
  const m = Math.floor((elapsed % 3600) / 60)
  const s = elapsed % 60
  const mmss = `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
  return <span className="tabular-nums text-xs text-muted-foreground">{h > 0 ? `${h}:${mmss}` : mmss}</span>
}

// 過去の議事録ダイアログ。一覧 → 1 クリックで本文表示（打合せ中の「過去の議論どうなってたっけ？」に即応）。
function MinutesDialog({
  open,
  onOpenChange,
  projectDir,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  projectDir: string | undefined
}) {
  useUiTranslation()
  const [entries, setEntries] = useState<MinutesEntry[] | null>(null)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const [doc, setDoc] = useState<MinutesEntry | null>(null)

  // 閉じるときに一覧・表示中ドキュメントをリセットする（次回 open で再取得）。
  const handleOpenChange = (next: boolean) => {
    if (!next) {
      setEntries(null)
      setError(null)
      setDoc(null)
    }
    onOpenChange(next)
  }

  useEffect(() => {
    if (!open || !projectDir) return
    let cancelled = false
    listMinutes({ repoRoot: REPO_ROOT, projectDir })
      .then((result) => {
        if (!cancelled) setEntries(result)
      })
      .catch((e: unknown) => {
        if (!cancelled) setError(errorUiMessage(e))
      })
    return () => {
      cancelled = true
    }
  }, [open, projectDir])

  if (open && doc && projectDir) {
    return <MarkdownPreviewDialog projectDir={projectDir} relPath={doc.relPath} open readOnly
      source="shepherd-past-minutes" onOpenChange={(next) => !next && setDoc(null)} />
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="flex max-h-[80vh] flex-col sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <BookOpen className="size-4" />
            {uiT("過去の議事録")}
          </DialogTitle>
        </DialogHeader>
        <ScrollViewport className="min-h-0 flex-1">
          {error && <p className="px-1 py-2 text-sm text-destructive">{renderUiMessage(error)}</p>}
          {entries == null && !error ? (
            <p className="flex items-center gap-2 px-1 py-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />
              {uiT("読み込み中…")}</p>
          ) : entries != null && entries.length === 0 ? (
            <p className="px-1 py-2 text-sm text-muted-foreground">
              {uiT("議事録はまだありません（会議を終了すると 1_Communication/Minutes/ に生成されます）。")}</p>
          ) : (
            <ul className="space-y-0.5">
              {entries?.map((entry) => (
                <li key={entry.relPath}>
                  <button
                    type="button"
                    onClick={() => setDoc(entry)}
                    className="flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm hover:bg-accent"
                  >
                    <FileText className="size-4 shrink-0 text-muted-foreground" />
                    <span className="truncate">{entry.name}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </ScrollViewport>
      </DialogContent>
    </Dialog>
  )
}

// listen 完了の `minutes_written` が載せる minutes_path は絶対パス（cli の PostMeetingCompleted）。
// 本文の所有者（useProjectFile）はプロジェクト相対パスで主体を決めるので、プロジェクト配下に
// 収まるときだけ相対化して返す（収まらない / パス不明なら undefined = 読まず編集させない。#1466）。
// post-meeting の成果物ステップ（slack #2072 / pdf #2042 / meeting_diagram #2540）が soft-fail した記録の文言（#2204）。
// 議事録自体は書けているので run は失敗扱いにしない。文言は step ごとに固定し、未知の step は
// error をそのまま出す（grill 修正提案 3）。
function postMeetingStepWarningText(warning: PostMeetingStepWarning): string {
  if (warning.step === "slack") return uiT("通知先への投稿に失敗しました（議事録は保存済み）")
  if (warning.step === "pdf") return uiT("PDF を作れませんでした")
  if (warning.step === "meeting_diagram") return uiT("会議の図解を作れませんでした")
  return warning.error
}

// listen（会議直後の post-meeting）と議事録化ジョブ（取り込み #1294 / 再議事録化 #1105）の
// 両方から使う warn 表示（#2204）。完了/失敗表示とは独立の行として積む。
function PostMeetingWarnings({ warnings }: { warnings: PostMeetingStepWarning[] }) {
  if (warnings.length === 0) return null
  return (
    <>
      {warnings.map((warning, i) => (
        <Notice key={`${warning.step}-${i}`}>
          {postMeetingStepWarningText(warning)}
        </Notice>
      ))}
    </>
  )
}

// 議事録化の進捗行（取り込み #1294 / 再議事録化 #1105 で共通）。生成中は別プロジェクトへ
// 切り替えても走り続けるので（#1655）、止める手段はこの停止ボタンだけになる。
/** 「m:ss」。言語によらない表記（#2954）。 */
function formatClock(seconds: number): string {
  const total = Math.max(0, Math.round(seconds))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/** 会議後の文字起こしの進み具合（#2954）。見込みは直近の速さからの目安で、止まったかの判断には使わない。 */
function TranscriptionProgress({ progress }: { progress: NonNullable<ListenSession['postProgress']> }) {
  return (
    <span data-testid="transcription-progress" className="mt-1 block text-[11px] text-muted-foreground">
      {uiT('区間 {{done}} / {{total}}・音声 {{position}} / {{length}}', {
        done: progress.done,
        total: progress.total,
        position: formatClock(progress.audio_position_s),
        length: formatClock(progress.audio_total_s),
      })}
      {' · '}
      {progress.eta_s == null
        ? uiT('残り時間の見込みを計算中')
        : uiT('残り約 {{minutes}} 分（目安）', { minutes: Math.max(1, Math.ceil(progress.eta_s / 60)) })}
    </span>
  )
}

function GeneratingRow({ label, onStop, active }: { label: string; onStop: () => void; active: boolean }) {
  useUiTranslation()
  useStopOnEscape(active, onStop)
  return (
    <div className="flex items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-3 text-sm text-muted-foreground">
      <Loader2 className="size-4 shrink-0 animate-spin" />
      <span className="min-w-0 flex-1">{label}</span>
      <Button variant="outline" size="sm" onClick={onStop} className="h-7 shrink-0 gap-1 text-xs">
        <Square className="size-3 fill-current" />
        {uiT("停止")}</Button>
    </div>
  )
}

/** チャットの議事録の実行中の 1 行。取り込み中か、何日目を作っているか（#164）。 */
function chatMinutesProgressLabel(run: ChatMinutesRun | undefined): string {
  if (!run?.pending) return uiT("会話を取り込んでいます…")
  if (run.pending.length === 0) return uiT("取り込んだ会話を確認しています…")
  return uiT("議事録を作っています…（{{current}} / {{total}} 日）", {
    current: Math.min(run.days.length + 1, run.pending.length),
    total: run.pending.length,
  })
}

// 会議後に作るもの（PDF 版・会議の図解）の選択と進み具合（#2544）。会議の終わり・議事録の作り直し・
// 録音の取り込みの開始時に出し、議事録ができた時点で決まる。既定のままなら何もしなくてよい
// （「実行」は早めに確定するだけ）。× で閉じたら作らない。どの画面にいても同じ位置に出すので、
// ペインの右下に重ねる。
function PostMeetingExtrasCard({ projectDir }: { projectDir: string }) {
  useUiTranslation()
  const { extras, toggle, confirm, dismiss } = usePostMeetingExtras()
  const extra: PostMeetingExtras | undefined = extras[projectDir]
  if (!extra) return null
  const labelOf = (name: string) => ("catalog" in extra ? extra.catalog?.find((s) => s.name === name)?.label : undefined) ?? name
  const closable = extra.phase !== "running"
  return (
    <section
      aria-label={uiT("会議後に作るもの")}
      className="pointer-events-auto absolute right-4 bottom-4 z-10 flex w-80 max-w-[calc(100%-2rem)] flex-col gap-3 rounded-lg border border-border bg-background p-4 text-sm shadow-lg"
    >
      <div className="flex items-center gap-2">
        <Sparkles className="size-4 shrink-0 text-primary" />
        <span className="min-w-0 flex-1 font-medium">{uiT("会議後に作るもの")}</span>
        {closable && (
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => dismiss(projectDir)}
            aria-label={extra.phase === "selecting" || extra.phase === "queued" ? uiT("作らずに閉じる") : uiT("閉じる")}
          >
            <X className="size-4" />
          </Button>
        )}
      </div>
      {extra.phase === "selecting" && (
        <>
          {extra.catalog === null ? (
            extra.catalogFailed ? (
              <p className="text-xs text-destructive">{uiT("項目を読み込めませんでした。議事録はこのまま作られます。")}</p>
            ) : (
              <p className="flex items-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="size-3 animate-spin" />
                {uiT("項目を読み込んでいます…")}</p>
            )
          ) : (
            <div className="flex flex-col gap-2">
              {extra.catalog.map((step) => (
                <label key={step.name} className="flex cursor-pointer items-center gap-2">
                  <Checkbox checked={extra.checked.includes(step.name)} onCheckedChange={() => toggle(projectDir, step.name)} />
                  <span>{uiT(step.label)}</span>
                </label>
              ))}
            </div>
          )}
          <p className="text-xs text-muted-foreground">{uiT("議事録ができたら、チェックした項目を作ります。作らないときは × で閉じてください。")}</p>
          <div>
            <Button size="sm" onClick={() => confirm(projectDir)} disabled={extra.catalog === null} className="h-7 text-xs">
              {uiT("実行")}</Button>
          </div>
        </>
      )}
      {extra.phase === "queued" && (
        <p className="text-xs text-muted-foreground">
          {extra.steps.length > 0
            ? uiT("議事録ができたら作ります:") + " " + extra.steps.map((name) => uiT(labelOf(name))).join(" / ")
            : uiT("何も作りません。")}
        </p>
      )}
      {(extra.phase === "running" || extra.phase === "finished") && (
        <>
          <ul className="flex flex-col gap-1.5">
            {extra.steps.map((name) => {
              const progress = extra.progress[name]
              return (
                <li key={name} className="flex items-center gap-2">
                  {progress === "written" ? (
                    <CheckCircle2 className="size-4 shrink-0 text-emerald-600" />
                  ) : progress === "failed" ? (
                    <AlertTriangle className="size-4 shrink-0 text-amber-500" />
                  ) : (
                    <Loader2 className={cn("size-4 shrink-0", progress === "running" && "animate-spin")} />
                  )}
                  <span className="min-w-0 flex-1">{uiT(labelOf(name))}</span>
                </li>
              )
            })}
          </ul>
          {extra.phase === "running" && (
            <p className="text-xs text-muted-foreground">{uiT("作成しています…（会議の図解は数分かかることがあります）")}</p>
          )}
          {extra.phase === "finished" && extra.steps.some((name) => extra.progress[name] === "written") && (
            <p className="text-xs text-muted-foreground">{uiT("作成しました。図解は 1_Communication/Materials/、PDF は議事録と同じフォルダにあります。")}</p>
          )}
          <PostMeetingWarnings warnings={extra.warnings} />
        </>
      )}
      {extra.phase === "skipped" && (
        <p className="text-xs text-muted-foreground">
          {extra.reason === "minutes_not_written"
            ? uiT("議事録ができなかったため、作りませんでした。")
            : extra.reason === "busy"
              ? uiT("前の会議の成果物を作成中のため、作りませんでした。")
              : uiT("項目を読み込めなかったため、作りませんでした。")}
        </p>
      )}
    </section>
  )
}

function RailDivider({ label }: { label: string }) {
  return (
    <div className="flex items-center gap-2 px-2 pb-1 pt-3">
      <span className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span>
      <div className="h-px flex-1 bg-border" />
    </div>
  )
}

// 会議の開始から録音が始まるまで（#3442）と、「終了」から会議後の処理が畳み終わるまで
// （#3361）は、ステータス欄の小さい文言では待つべきか判断できない。見えている画面の
// 上下左右の中央に見出しで状態を示す。スクロールの外に重ねるのでスクロールしても中央に
// 留まり、pointer-events-none で下の進捗・終了・強制終了・チャットの操作は奪わない。
// 見出しは不透明に近い札に載せて、下の文字と重なっても読めるようにする。親は relative であること。
function MeetingProgressOverlay({ label }: { label: "会議の開始処理中です" | "会議の終了処理中です" }) {
  return (
    <div data-meeting-progress-overlay className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center p-6">
      <div role="status" className="flex max-w-full flex-col items-center gap-3 rounded-lg border border-border bg-background/95 px-8 py-6 text-center shadow-lg backdrop-blur-sm">
        <Loader2 className="size-8 animate-spin text-muted-foreground" />
        <h2 className="text-sm font-semibold">{uiT(label)}</h2>
      </div>
    </div>
  )
}

const POST_STEP_LABELS = { recording: '録音を確定', transcription: '録音全体を文字起こし', minutes: '議事録を生成' } as const

// 「戻る」で札に回した、同じプロジェクトの会議（#3474）。後処理が続いていること・終わったこと・
// 失敗したことをここで見せ、押すとその会議の画面（進み具合・強制終了・議事録）を開き直す。
// 札は利用者が開き直して「スタンバイに戻る」で畳むまで残る。
function BackgroundMeetings({ meetings, onOpen }: { meetings: ListenSession[]; onOpen: (id: string) => void }) {
  useUiTranslation()
  if (meetings.length === 0) return null
  return (
    <ul aria-label={uiT("前の会議")} className="flex flex-col gap-1">
      {meetings.map((m) => {
        const failed = m.phase === "failed" || m.errorMsg != null
        const done = !failed && m.minutes != null
        const time = m.sessionTs
          ? formatSessionTs(m.sessionTs)
          : m.startedAt != null ? new Date(m.startedAt).toTimeString().slice(0, 5) : ""
        const status = failed
          ? uiT("失敗しました")
          : done
            ? uiT("議事録ができました")
            : m.phase === "post" && m.postStep && m.postStep !== "done"
              ? uiT("処理中（{{step}}）", { step: uiT(POST_STEP_LABELS[m.postStep]) })
              : uiT("会議の終了処理中です")
        return (
          <li key={m.id}>
            <button
              type="button"
              onClick={() => onOpen(m.id)}
              data-meeting-state={failed ? "failed" : done ? "done" : "processing"}
              className="flex w-full items-center gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-left text-xs hover:bg-accent"
            >
              {failed ? (
                <AlertTriangle className="size-4 shrink-0 text-destructive" />
              ) : done ? (
                <CheckCircle2 className="size-4 shrink-0 text-emerald-600" />
              ) : (
                <Loader2 className="size-4 shrink-0 animate-spin text-muted-foreground" />
              )}
              <span className="font-medium">{uiT("前の会議（{{time}} 開始）", { time })}</span>
              <span className="min-w-0 flex-1 truncate text-muted-foreground">{status}</span>
            </button>
          </li>
        )
      })}
    </ul>
  )
}

export function ShepherdPane({ avatarActive = true }: { avatarActive?: boolean }) {
  const activeProject = useActiveProject()
  return (
    <div className="relative h-full min-h-0 w-full">
      <ShepherdPaneBody avatarActive={avatarActive} />
      {activeProject?.path && <PostMeetingExtrasCard projectDir={activeProject.path} />}
    </div>
  )
}

function ShepherdPaneBody({ avatarActive }: { avatarActive: boolean }) {
  const [delayedSettingBusy, setDelayedSettingBusy] = useState(false)
  useUiTranslation()
  const activeProject = useActiveProject()
  // 見るのは shepherd 自身の状態だけ。畳んだ全体状態を使うと、Node.js が無い端末で
  // husky の資料化ツール取得が失敗したときに listen/join まで開始不可になる（#1573）。
  // 依存パックの plugin が断られただけなら会議は始められる（#59。断られたことは進捗表示と RunLog に残る）。
  const setupPhase = shepherdSetupPhase(useSetupState().states.shepherd)
  const setupReady = setupPhase === "completed"
  // 会議セッション本体は App 直下の ListenSessionProvider が会議 1 本ごとに保持する（#1212・#3474）。
  // ペインはアクティブプロジェクト分のセッションを描画するだけで、プロセスの寿命を持たない。
  const {
    sessions,
    liveSession,
    start: startListen,
    stop: stopListen,
    kill: killListen,
    background: backgroundListen,
    clear: clearListen,
  } = useListenSession()
  // 札から開き直した会議（#3474）。閲覧中の選択なので、プロジェクト切替で外す。
  const [openedMeetingId, setOpenedMeetingId] = useState<string | null>(null)
  // 値は録音の session_ts。プロジェクト切替で外すので、探す先は常に表示中のプロジェクト。

  const [joinUrl, setJoinUrl] = useState("")
  // 聴取言語（`--lang`、#1732）。既定は CLI と同じ ja で、何も触らなければ従来挙動。
  // セッション限りで、プロジェクト設定への永続化は持たない。
  const [language, setLanguage] = useState<ShepherdLanguage>(DEFAULT_SHEPHERD_LANGUAGE)
  const startTrigger = useRef<HTMLButtonElement>(null)
  const [confirmStart, setConfirmStart] = useState<{
    options: StartListenOptions
    liveId?: string
  } | null>(null)
  const startIsCurrent = confirmStart !== null && confirmStart.options.projectDir === activeProject?.path &&
    confirmStart.liveId === liveSession?.id
  if (confirmStart && !startIsCurrent) setConfirmStart(null)
  // 議事録生成中の強制終了の確認（#1728）。停止に時間ベースの自動 kill は無く、畳めないまま
  // 止まったときの唯一の出口がこの操作なので、生成中でも押せる導線を出しつつ確認を挟む。
  const [confirmKillPost, setConfirmKillPost] = useState(false)
  // standby のステータス表示（lead 失敗等）。live 中のステータスはセッション側が持つ。
  const [statusLine, setStatusLine] = useState<UiMessage | string | null>(null)
  // 会議中の議事録生成ダイアログ / lead
  const [minutesOpen, setMinutesOpen] = useState(false)
  // lead（次回会議の準備）の開始時刻。走行中かどうかと Agent 一覧の経過表示の基点を兼ねる。
  const [leadStartedAt, setLeadStartedAt] = useState<number | null>(null)
  const [leaderDoc, setLeaderDoc] = useState<string | null>(null)
  // standby の議事録レール（過去の議事録を常設リスト表示）
  const paneLayout = usePaneLayout()
  const railOpen = paneLayout.opened["minutes-list"]
  // 未議事録の記録（#1105）: transcript は残っているが議事録化できていない録音。区切り線の下に並べ、
  // 選択 → 中央でプレビュー + 「議事録化を実行」→ regenerate を走らせる。
  const [recordings, setRecordings] = useState<Recording[] | null>(null)
  const [recordingsError, setRecordingsError] = useState<UiMessage | string | null>(null)
  const [selectedRecording, setSelectedRecording] = useState<Recording | null>(null)
  // 外部の記録から議事録を作成（#1294）: 右ツリーの 📎 選択（selectedPaths）でファイルを受け取り、
  // ingest を走らせる中央ビュー。選択の実体は Layout の共有コンテキストにある。
  const selectedPathsCtx = useSelectedPaths()
  // チャットから議事録を作る表示（#164）も同じ場所に出すので、どちらか 1 つだけを開く。
  const [makerView, setMakerView] = useState<"import" | "chat" | null>(null)
  const importOpen = makerView === "import"
  const chatOpen = makerView === "chat"
  // 会話を取り込める connector が入っているときだけ、チャットの項目を出す。
  const [canFetchChat, setCanFetchChat] = useState(false)
  // 議事録化（外部取り込み #1294 / 再議事録化 #1105）の実体は App 直下の MinutesJobProvider が
  // projectDir 単位で持つ（#1655）。ペインは購読して描画するだけで、プロセスの寿命を持たない。
  // これにより議事録化の最中に別プロジェクトへ切り替えてもプロセスが生き続け、戻れば進捗・結果が
  // 復元される（listen #1212 / ToDo 取込み #1084 と同じ方式）。
  const {
    jobs: minutesJobs,
    results: minutesResults,
    chats: chatMinutesRuns,
    start: startMinutesJob,
    cancel: cancelMinutesJob,
    dismiss: dismissMinutesJob,
  } = useMinutesJob()

  // アクティブプロジェクトの会議（開始順）。同じプロジェクトでも、前の会議の後処理中に次を始められる（#3474）。
  const projectSessions = useMemo(
    () => Object.values(sessions).filter((s) => s.projectDir === activeProject?.path),
    [sessions, activeProject?.path]
  )
  // 画面に出す会議: 札から開き直した会議 → 聞き取り中の会議 → 「戻る」を押していない最新の会議。
  // どれも無ければ standby（議事録閲覧 + 開始導線）を描画する。
  const session =
    projectSessions.find((s) => s.id === openedMeetingId) ??
    projectSessions.find((s) => s.phase === "live" && !s.stopRequested) ??
    projectSessions.filter((s) => !s.backgrounded).at(-1)
  // 画面に出していない同じプロジェクトの会議。札として standby と会議中の画面に並べる。
  const otherSessions = projectSessions.filter((s) => s !== session)
  const isStandby = session == null
  const [inputClock, setInputClock] = useState(() => Date.now())
  useEffect(() => {
    if (session?.phase !== 'live') return
    const timer = window.setInterval(() => setInputClock(Date.now()), 2000)
    return () => window.clearInterval(timer)
  }, [session?.phase])

  const requestStart = (trigger: HTMLButtonElement, url?: string) => {
    if (!activeProject?.path) return
    startTrigger.current = trigger
    setConfirmStart({
      options: {
        repoRoot: REPO_ROOT,
        projectDir: activeProject.path,
        projectName: activeProject.name,
        joinUrl: url,
        language,
      },
      liveId: liveSession?.id,
    })
  }

  const acceptStart = () => {
    if (!confirmStart || !startIsCurrent) return
    if (confirmStart.liveId) stopListen(confirmStart.liveId, "stop_and_start")
    startListen(confirmStart.options)
    setConfirmStart(null)
  }

  // 終了処理中の「戻る」（#3474）。プロセスは止めず、この会議を札に回して聴取を始める画面へ戻す。
  // 押した事実を先に残す（#2931 の regenerate_requested と同じ）。
  const backFromMeeting = (meeting: ListenSession) => {
    recordAppDiagnostic({
      event: "listen_back",
      session: meeting.sessionTs ?? null,
      reason: meeting.phase === "post" ? "back_while_post" : "back_while_stopping",
    })
    backgroundListen(meeting.id)
    setOpenedMeetingId(null)
  }

  // 終わった会議を畳む（「スタンバイに戻る」）。開き直していた会議なら、その選択も外す。
  const clearMeeting = (meeting: ListenSession) => {
    clearListen(meeting.id)
    setOpenedMeetingId(null)
  }

  const leadRunning = leadStartedAt != null

  const runLead = () => {
    const projectDir = activeProject?.path
    if (!projectDir || leadRunning) return
    setLeadStartedAt(Date.now())
    setStatusLine(null)
    const { promise } = runShepherdLead({ repoRoot: REPO_ROOT, projectDir })
    promise
      .then((markdown) => setLeaderDoc(markdown))
      .catch((e: unknown) => setStatusLine(uiMessage("lead 失敗: {{value0}}", { value0: e instanceof Error ? e.message : String(e) })))
      .finally(() => setLeadStartedAt(null))
  }

  const projectPath = activeProject?.path

  // チャットのメンション（#177）。watch は provider が持ち、ここは開いた案件を知らせて一覧と確認を描くだけ。
  // 確認は今の画面に重ねて開くので、会議中に開いても録音を止めない（AC-16）。
  const reactMentions = useReactMentions()
  const openMentions = reactMentions?.open
  useEffect(() => {
    if (projectPath) openMentions?.(projectPath)
  }, [projectPath, openMentions])
  const projectMentions = projectPath ? reactMentions?.projects[projectPath] : undefined
  const mentions = projectMentions?.mentions ?? []
  const [reviewing, setReviewing] = useState<{ project: string; id: string } | null>(null)
  const reviewOpen = projectPath != null && reviewing?.project === projectPath
  const reviewMention = reviewOpen ? mentions.find((m) => m.id === reviewing.id) : undefined
  const openReview = (id: string) => projectPath && setReviewing({ project: projectPath, id })
  // 直しかけの文は、確認を閉じても案件を切り替えても残す。
  const [mentionEdits, setMentionEdits] = useState<Record<string, string>>({})
  const [mentionSource, setMentionSource] = useState<string | null>(null)

  // このプロジェクトの議事録化ジョブと生成結果（#1655）。進捗・失敗・停止導線はすべてここから導出し、
  // ペイン側に実行状態を持たない。
  const minutesJob = projectPath ? minutesJobs[projectPath] : undefined
  const minutesResult = projectPath ? minutesResults[projectPath] : undefined
  const chatRun = projectPath ? chatMinutesRuns[projectPath] : undefined
  const chatRunning = minutesJob?.target.kind === "chat" && minutesJob.status === "running"
  const importRunning = minutesJob?.target.kind === "import" && minutesJob.status === "running"
  const importError =
    minutesJob?.target.kind === "import" && minutesJob.status === "failed" ? renderUiMessage(minutesJob.error) : null
  // 成果物ステップ（slack/pdf）の soft-fail（#2204）。他 kind のジョブの warnings が
  // 取り込み/再議事録化のどちらか一方のビューへ漏れないよう、target.kind で同じガードを掛ける。
  const importWarnings = minutesJob?.target.kind === "import" ? minutesJob.warnings : []
  // 取り込み対象はジョブが持つファイルを優先する。📎 選択はプロジェクト切替で消えるため、
  // 切替を跨いで生き延びたジョブの再試行を選択に頼ると対象を見失う。
  const importJobFilePath = minutesJob?.target.kind === "import" ? minutesJob.target.filePath : null
  const regenTs = minutesJob?.target.kind === "regenerate" ? minutesJob.target.sessionTs : null
  const regenRunningTs = regenTs != null && minutesJob?.status === "running" ? regenTs : null
  const regenError = regenTs != null && minutesJob?.status === "failed" ? renderUiMessage(minutesJob.error) : null
  const regenWarnings = minutesJob?.target.kind === "regenerate" ? minutesJob.warnings : []
  // selectedRecording は選択時のスナップショット。処理中か（#2931）は最新の一覧から引く。
  const selectedLive = selectedRecording
    ? (recordings?.find((r) => r.sessionTs === selectedRecording.sessionTs) ?? selectedRecording)
    : null
  // 「この録音は今処理中か」: この desktop の作り直しジョブか、別の処理がロックを持っている（#2931）。
  const processing = (rec: Recording | null) => rec != null && (regenRunningTs === rec.sessionTs || rec.busy === true)

  // 未議事録の記録の取得（listRecordings は新しい順で全録音を返すので minutesRel===null に絞る）。
  // 同期 setState を持たず .then/.catch でのみ反映する（cascading render 回避）。
  const fetchRecordings = useCallback(
    (dir: string, isCancelled?: () => boolean) =>
      listRecordings({ repoRoot: REPO_ROOT, projectDir: dir })
        .then((result) => {
          if (!isCancelled?.()) {
            const pending = result.filter((r) => r.minutesRel === null)
            setRecordings(pending)
            setSelectedRecording((selected) => selected && !pending.some((r) => r.sessionTs === selected.sessionTs) ? null : selected)
          }
        })
        .catch((e: unknown) => {
          if (!isCancelled?.()) setRecordingsError(errorUiMessage(e))
        }),
    []
  )

  const reloadRecordings = useCallback(
    (dir: string) => {
      setRecordingsError(null)
      setRecordings(null)
      return fetchRecordings(dir)
    },
    [fetchRecordings]
  )

  // standby に入るたび（初回マウント / 会議後の復帰 / プロジェクト切替）に議事録・未議事録の両一覧を
  // 読み直す。生成直後の議事録がリストに現れ、議事録化済みになった録音が未議事録から外れることを保証する。
  // ジョブの状態遷移（開始 / 失敗）と生成結果の世代も契機に含め、議事録化の結末に両レールが追随する。
  const paneStandby = isStandby
  usePaneAvailability("minutes-list", avatarActive && paneStandby)
  const minutesJobStatus = minutesJob?.status ?? null
  const minutesResultVersion = minutesResult?.version ?? 0
  // 議事録一覧（#3636）は表示中の階層だけを読み、整備などで議事録が動いた合図（右ツリーと共有する
  // refreshSignal）・画面への復帰・議事録化の結末で読み直す。フォーカス復帰は hook が見る。
  const minutesTree = useMinutesTree(projectPath, {
    standby: paneStandby,
    active: avatarActive,
    job: minutesJobStatus,
    result: minutesResultVersion,
    files: selectedPathsCtx.refreshSignal ?? 0,
  }, paneStandby)
  const refreshMinutesTree = minutesTree.refresh
  const { selectedMinutes, preview, openedChat, openMinutes, resume, close, clear, selectGenerated } = useSelectedMinutes(projectPath, refreshMinutesTree)
  // プロジェクト切替時は前プロジェクトの議事録選択・一覧を持ち越さない。effect ではなく
  // render 中の state 調整パターンで畳む（react-hooks/set-state-in-effect 回避）。
  const [lastMinutesDir, setLastMinutesDir] = useState(projectPath)
  if (projectPath !== lastMinutesDir) {
    setLastMinutesDir(projectPath)
    setOpenedMeetingId(null)
    clear()
    // 未議事録レールも前プロジェクトを持ち越さない（regenerate プロセス自体の停止は下の effect で行う）。
    setSelectedRecording(null)
    setRecordings(null)
    setRecordingsError(null)
    // 外部取り込みビュー（#1294）は、切替先で議事録化ジョブが生きているときだけ開いた状態で
    // 復帰する（ジョブは切替を跨いで走り続けるので、進捗をそのまま見せる。#1655）。
    // チャットは、終わった結果も閉じるまで残っているので、それも見せる（#164）。
    setMakerView(minutesJob?.target.kind === "import" ? "import" : chatRun ? "chat" : null)
  }

  // ジョブが生成した議事録を中央へ載せる（起動元プロジェクトへ戻った時点で適用される。#1655）。
  // 適用済みの世代をプロジェクトごとに覚えることで、一度読んで閉じた議事録が切替のたびに
  // 開き直されない。effect ではなく描画時の state 調整パターンで畳む（
  // react-hooks/set-state-in-effect 回避）。
  const [appliedResults, setAppliedResults] = useState<Record<string, number>>({})
  if (projectPath && minutesResult && appliedResults[projectPath] !== minutesResult.version) {
    setAppliedResults((prev) => ({ ...prev, [projectPath]: minutesResult.version }))
    selectGenerated(minutesResult.minutes.relPath)
    setSelectedRecording(null)
    setMakerView(null)
  }

  useEffect(() => {
    if (!paneStandby || !projectPath) return
    let cancelled = false
    // ジョブ実行中は録音一覧を取り直さない（#2931）: 一覧は各録音のロックを一瞬取るので、起動直後の
    // 自分のジョブと取り合う。ジョブが終われば status が変わり取り直す。
    if (minutesJobStatus !== "running") void fetchRecordings(projectPath, () => cancelled)
    return () => {
      cancelled = true
    }
  }, [paneStandby, projectPath, minutesJobStatus, minutesResultVersion, fetchRecordings])

  // Only check success records for recordings already known to be busy. No lock is taken while waiting.
  const busySessions = (recordings ?? []).filter((r) => r.busy === true).map((r) => r.sessionTs).sort().join(",")
  useEffect(() => {
    if (!paneStandby || !projectPath || !busySessions || minutesJobStatus === "running") return
    let cancelled = false
    let timer: number
    const check = async () => {
      const results = await Promise.all(busySessions.split(",").map((ts) => recordingHasMinutes(projectPath, ts)))
      if (cancelled) return
      if (results.some(Boolean)) {
        refreshMinutesTree("recording_done")
        await fetchRecordings(projectPath, () => cancelled)
      }
      if (!cancelled) timer = window.setTimeout(check, 30_000)
    }
    timer = window.setTimeout(check, 30_000)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [paneStandby, projectPath, busySessions, minutesJobStatus, refreshMinutesTree, fetchRecordings])

  const workspace = useOptionalWorkspaceFocus()
  const focusRequest = workspace?.focusRequest
  const [appliedFocusNonce, setAppliedFocusNonce] = useState(0)
  // プロジェクト切替の state 調整（上の lastMinutesDir）より後に置くので、切替と同じ描画で届いた要求は
  // 切替のリセットの後に適用される。
  if (projectPath && focusRequest?.agent === "meeting" && focusRequest.projectPath === projectPath &&
      focusRequest.nonce !== appliedFocusNonce) {
    setAppliedFocusNonce(focusRequest.nonce)
    const target = focusRequest.target
    if (target.kind === "minutes-correction") {
      resume(target.chatKey, true)
    } else if (target.kind === "meeting") {
      // 議事録生成の作業行（#3616）。その会議を主役にし、議事録ができていればその本文を開く。
      // 前に開いていた議事録・記録・取り込みの表示は持ち越さない。
      setSelectedRecording(null)
      setMakerView(null)
      const meeting = projectSessions.find((s) => s.id === target.meetingId)
      setOpenedMeetingId(meeting ? meeting.id : null)
      if (target.minutesRelPath) resume(target.minutesRelPath, false)
      else close()
    }
  }
  // 画面に出している会議（#3616）。議事録生成の完了通知は、その会議を見ているときだけ取り下げる。
  useRegisterViewedWork(projectPath && avatarActive && session ? {
    projectPath,
    agent: "meeting",
    target: { kind: "meeting", meetingId: session.id },
  } : null)
  useRegisterViewedWork(projectPath && selectedMinutes && preview ? {
    projectPath,
    agent: "meeting",
    target: { kind: "minutes-correction", chatKey: selectedMinutes.chatKey },
  } : null)
  const correctTurnId = openedChat?.turns.at(-1)?.id
  const stoppedCorrectionEscape = useRef(false)
  useEffect(() => { stoppedCorrectionEscape.current = false }, [openedChat?.thinking, correctTurnId])

  // 未議事録の記録を中央プレビューに開く（議事録ビュー・取り込みビューとは相互排他）。
  function openRecording(rec: Recording) {
    clear()
    setMakerView(null)
    setSelectedRecording(rec)
  }

  // 外部の記録から議事録を作成（#1294）: 中央を取り込みビューへ切り替え、右ツリーを開いて
  // ファイルの 📎 選択を促す。実際のファイル選択は ProjectTree（右ペイン）側で行う。
  // 導線はコックピットの補助アクション行のみ（#1298）＝ 議事録・未議事録が未選択のときだけ呼ばれる。
  const openImport = useCallback(() => {
    setMakerView("import")
    selectedPathsCtx.openTree()
  }, [selectedPathsCtx])

  // 選択中の録音の議事録化をやり直す（#1105）。実行は provider が持つので、ここは要求を出すだけ。
  const startRegenerate = useCallback(
    (rec: Recording) => {
      if (!projectPath) return
      // 押した事実を先に残す（#2931）。provider の二重起動ガードに飲まれた押下も、押したことは記録に残る。
      recordAppDiagnostic({ event: "regenerate_requested", session: rec.sessionTs })
      startMinutesJob({
        repoRoot: REPO_ROOT,
        projectDir: projectPath,
        target: { kind: "regenerate", sessionTs: rec.sessionTs },
      })
    },
    [projectPath, startMinutesJob]
  )

  // 右ツリーで 📎 選択されたファイルの取り込み + 議事録化を実行する（#1294）。
  // 対象ファイルはジョブが持つので、📎 選択はここで役目を終える（プロジェクト切替で消える選択に
  // 再試行を依存させない）。
  const startImport = useCallback(
    (filePath: string) => {
      if (!projectPath) return
      startMinutesJob({ repoRoot: REPO_ROOT, projectDir: projectPath, target: { kind: "import", filePath } })
      selectedPathsCtx.clear()
    },
    [projectPath, startMinutesJob, selectedPathsCtx]
  )

  // チャットの会話を取り込み、日ごとの議事録を作る（#164）。実行は provider が持つ。
  const startChatMinutes = useCallback(() => {
    if (!projectPath) return
    setMakerView("chat")
    recordAppDiagnostic({ event: "chat_minutes", chat_action: "requested" })
    startMinutesJob({ repoRoot: REPO_ROOT, projectDir: projectPath, target: { kind: "chat" } })
  }, [projectPath, startMinutesJob])

  useEffect(() => {
    if (!paneStandby || !avatarActive || !projectPath) return
    let cancelled = false
    listConnectors(REPO_ROOT)
      .then((connectors) => { if (!cancelled) setCanFetchChat(canFetchConversations(connectors)) })
      .catch(() => {
        if (cancelled) return
        setCanFetchChat(false)
        recordAppDiagnostic({ event: "chat_minutes", chat_action: "list_failed" })
      })
    return () => { cancelled = true }
  }, [paneStandby, avatarActive, projectPath])

  // ペインがローカルに抱える唯一の犬起動（lead）の稼働を、単一観測点へ publish する（#1395）。
  // 議事録化（#1655）と listen（#1212）は provider 由来なのでここには現れない。
  const leadRuns = useMemo<AgentRunInput[]>(
    () =>
      projectPath && leadStartedAt != null
        ? [
            {
              id: `${projectPath}::meeting::lead`,
              projectPath,
              agent: "meeting",
              activity: "preparing-meeting",
              startedAt: leadStartedAt,
            },
          ]
        : [],
    [projectPath, leadStartedAt]
  )
  useRegisterAgentRuns(leadRuns)

  // 取り込み・チャットのビューを閉じる。読み終えた失敗は畳む（実行中のジョブには効かない = 遷移で止まらない）。
  const closeMaker = useCallback(() => {
    setMakerView(null)
    if (projectPath && makerView) dismissMinutesJob(projectPath, makerView)
  }, [projectPath, makerView, dismissMinutesJob])

  const canStart = setupReady && !!activeProject?.path && !delayedSettingBusy
  const languageOption = LANGUAGE_OPTIONS.find((o) => o.value === language)
  const joinTarget = joinUrl.trim()
  const joinUnsupported = joinTarget !== "" && !isSupportedMeetingUrl(joinTarget)

  // 取り込みビュー（#1294）の対象ファイル。実行中 / 失敗のジョブが持つファイルを優先し、
  // 無ければ右ツリーの 📎 選択（ちょうど 1 件の対応形式ファイル）を使う。
  const importPaths = selectedPathsCtx.paths
  const selectedCandidate = importPaths.length === 1 && isImportableFile(importPaths[0]) ? importPaths[0] : null
  const importCandidate = importJobFilePath ?? selectedCandidate
  const importCandidateLabel =
    importCandidate && projectPath && importCandidate.startsWith(`${projectPath}/`)
      ? importCandidate.slice(projectPath.length + 1)
      : importCandidate
  const importHint =
    importCandidate != null
      ? null
      : importPaths.length === 0
        ? uiT("右のツリーで取り込むファイルを 📎 選択してください")
        : importPaths.length > 1
          ? uiT("ファイルは 1 件だけ選択してください（現在 {{value0}} 件選択中）", { value0: importPaths.length })
          : uiT("選択中の項目は取り込めません。対応する形式のファイルを 1 件選択してください")

  // The dialog belongs to Shepherd, regardless of the current meeting phase.
  const phaseContent = (() => {
    // --- standby -------------------------------------------------------------
    if (!session) {
    return (
      <div className="flex h-full min-h-0 w-full">
        {/* 議事録レール: 過去の議事録を新しい順で常設リスト表示 */}
        {railOpen && (
          <PaneFrame paneId="minutes-list" className="border-r border-border">
            <div className="isolate flex items-center gap-1 p-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  if (!projectPath) return
                  refreshMinutesTree("manual")
                  void reloadRecordings(projectPath)
                }}
                disabled={!projectPath}
                className="flex-1 justify-start gap-2 text-xs"
                title={uiT("議事録・未議事録リストを再読み込み")}
              >
                <RefreshCw className="h-4 w-4" />
                {uiT("更新")}</Button>
              <PaneToggle paneId="minutes-list"
                className="h-8 w-8 shrink-0"
                title={uiT("議事録リストを折りたたむ")}
             />
            </div>
            <PaneViewport as="nav" paneId="minutes-list" aria-label={uiT("議事録・記録一覧")} className="px-2 pb-2">
              {/* 横スクロール（#1731）: 右ペインツリー（#1039）と同じ overflow-auto + min-w-max。
                レール幅を超える名称を truncate で諦めず、レール内の横スクロールで全文まで読む。 */}
              <MentionList mentions={mentions} unreadable={projectMentions?.unreadable} onSelect={openReview} />
              {(mentions.length > 0 || projectMentions?.unreadable) && <h3 className="px-2 py-1 text-xs font-medium">{uiT("議事録")}</h3>}
              <MinutesRailDir
                tree={minutesTree}
                relPath={MINUTES_ROOT}
                selectedRelPath={selectedMinutes?.relPath}
                onOpen={openMinutes}
              />

              {/* 未議事録の記録（#1105）: 区切り線の下に議事録化できていない録音を並べる。
                  全録音が議事録化済み（空）なら区切り線ごと出さず、レールを静かに保つ。 */}
              {recordingsError ? (
                <>
                  <RailDivider label={uiT("未議事録の記録")} />
                  <p className="px-2 py-2 text-xs text-destructive">{renderUiMessage(recordingsError)}</p>
                </>
              ) : recordings && recordings.length > 0 ? (
                <>
                  <RailDivider label={uiT("未議事録の記録 ({{value0}})", { value0: recordings.length })} />
                  {recordings.map((rec) => (
                    <button
                      key={rec.sessionTs}
                      type="button"
                      onClick={() => openRecording(rec)}
                      className={cn(
                        "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-xs",
                        selectedRecording?.sessionTs === rec.sessionTs
                          ? "bg-accent font-medium text-foreground"
                          : "text-muted-foreground hover:bg-accent/50"
                      )}
                      title={uiT("議事録化できていない録音（クリックで議事録化を実行）")}
                    >
                      {processing(rec) ? (
                        <Loader2 className="h-4 w-4 shrink-0 animate-spin text-amber-500" />
                      ) : (
                        <FileClock className="h-4 w-4 shrink-0 text-amber-500" />
                      )}
                      <span className="truncate">{formatSessionTs(rec.sessionTs)}</span>
                    </button>
                  ))}
                </>
              ) : null}
            </PaneViewport>
          </PaneFrame>
        )}

        {/* メイン領域: 取り込みビュー / 未議事録ビュー / 議事録ビュー / 会議コックピット（この順で優先） */}
        {chatOpen ? (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2">
              {!railOpen && (
                <PaneToggle paneId="minutes-list" className="h-8 w-8 shrink-0" title={uiT("議事録リストを開く")} />
              )}
              <Button variant="ghost" size="icon-sm" onClick={closeMaker} aria-label={uiT("会議コックピットに戻る")}>
                <ArrowLeft className="size-4" />
              </Button>
              <MessagesSquare className="size-4 shrink-0" />
              <span className="min-w-0 flex-1 truncate text-sm font-medium">{uiT("チャットから議事録を作成")}</span>
            </div>
            <ScrollViewport className="min-h-0 flex-1 px-6 py-6">
              <div className="flex w-full max-w-2xl flex-col gap-4">
                <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                  {uiT("チャットで増えた会話を取り込み、1 日 1 つの議事録を作ります。同じ日の会話が増えると作り直すので、その議事録に書き足した内容は消えます。")}
                </div>
                {chatRunning && (
                  <GeneratingRow
                    active={avatarActive}
                    label={chatMinutesProgressLabel(chatRun)}
                    onStop={() => projectPath && cancelMinutesJob(projectPath)}
                  />
                )}
                {chatRun && (
                  <ChatMinutesReport run={chatRun} onOpen={(relPath) => openMinutes({ name: basename(relPath), relPath })} />
                )}
                {!chatRunning && (
                  <div>
                    <Button onClick={startChatMinutes} disabled={!projectPath || minutesJob?.status === "running"} className="gap-2">
                      <Sparkles className="size-4" />
                      {uiT("もう一度実行")}
                    </Button>
                  </div>
                )}
              </div>
            </ScrollViewport>
          </div>
        ) : importOpen ? (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2">
              {!railOpen && (
                <PaneToggle paneId="minutes-list" className="h-8 w-8 shrink-0" title={uiT("議事録リストを開く")} />
              )}
              <Button variant="ghost" size="icon-sm" onClick={closeMaker} aria-label={uiT("会議コックピットに戻る")}>
                <ArrowLeft className="size-4" />
              </Button>
              <FileUp className="size-4 shrink-0" />
              <span className="min-w-0 flex-1 truncate text-sm font-medium">{uiT("外部の記録から議事録を作成")}</span>
            </div>
            <ScrollViewport className="min-h-0 flex-1 px-6 py-6">
              <div className="flex w-full max-w-2xl flex-col gap-4">
                {importRunning ? (
                  <>
                    <GeneratingRow
                      active={avatarActive}
                      label={uiT("議事録を生成しています…（音声の場合は文字起こしを含め数分かかることがあります）")}
                      onStop={() => projectPath && cancelMinutesJob(projectPath)}
                  />
                    <PostMeetingWarnings warnings={importWarnings} />
                  </>
                ) : (
                  <>
                    <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                      {uiT("シェパードが稼働しなかった会議も、他サービスの文字起こしテキストや録音の音声ファイルから議事録を作成できます。 ファイルをプロジェクトフォルダ内に配置し、右のツリーでそのファイルを 📎 選択してください。")}<span className="mt-1 block">{uiT("対応形式:") + " "}{IMPORT_EXTS.join(" ")}</span>
                    </div>
                    {importError && (
                      <Notice>
                        {renderUiMessage(importError)}
                      </Notice>
                    )}
                    <PostMeetingWarnings warnings={importWarnings} />
                    {importCandidate ? (
                      <div className="flex items-center gap-2 rounded-md border border-border px-3 py-2 text-sm">
                        <FileText className="size-4 shrink-0 text-muted-foreground" />
                        <span className="min-w-0 flex-1 truncate">{importCandidateLabel}</span>
                      </div>
                    ) : (
                      <p className="text-sm text-muted-foreground">{importHint}</p>
                    )}
                    <div>
                      <Button
                        onClick={() => importCandidate && startImport(importCandidate)}
                        disabled={!projectPath || !importCandidate || minutesJob?.status === "running"}
                        className="gap-2"
                      >
                        <Sparkles className="size-4" />
                        {importError ? uiT("議事録化を再試行") : uiT("議事録化を実行")}
                      </Button>
                    </div>
                  </>
                )}
              </div>
            </ScrollViewport>
          </div>
        ) : selectedRecording ? (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2">
              {!railOpen && (
                <PaneToggle paneId="minutes-list" className="h-8 w-8 shrink-0" title={uiT("議事録リストを開く")} />
              )}
              <Button variant="ghost" size="icon-sm" onClick={() => setSelectedRecording(null)} aria-label={uiT("会議コックピットに戻る")}>
                <ArrowLeft className="size-4" />
              </Button>
              <FileClock className="size-4 shrink-0 text-amber-500" />
              <span className="min-w-0 flex-1 truncate text-sm font-medium">
                {uiT("未議事録の記録 ·") + " "}{formatSessionTs(selectedRecording.sessionTs)}
              </span>
            </div>
            <ScrollViewport className="min-h-0 flex-1 px-6 py-6">
              <div className="flex w-full max-w-2xl flex-col gap-4">
                {regenRunningTs === selectedRecording.sessionTs ? (
                  <>
                    <GeneratingRow
                      active={avatarActive}
                      label={uiT("議事録を生成しています…（10 分以上、最長で会議と同じだけの時間がかかる場合があります）")}
                      onStop={() => projectPath && cancelMinutesJob(projectPath)}
                  />
                    <PostMeetingWarnings warnings={regenWarnings} />
                  </>
                ) : (
                  <>
                    {/* 別の処理が持っている録音は押させない（#2931）。判定は最後に一覧を取った時点、排他の正本は CLI（#2893）。 */}
                    <Notice role="status">
                      {processing(selectedLive)
                        ? uiT("この録音は会議後処理中です。終わると議事録に移ります。")
                        : uiT("この録音はまだ議事録化できていません。下のトランスクリプトを確認し、「議事録化を実行」で生成をやり直せます。")}
                    </Notice>
                    {selectedLive?.busy === null && (
                      <p className="text-xs text-muted-foreground">{uiT("処理中かどうかを確かめられませんでした。")}</p>
                    )}
                    {regenTs === selectedRecording.sessionTs && regenError && (
                      <Notice>
                        {renderUiMessage(regenError)}
                      </Notice>
                    )}
                    {regenTs === selectedRecording.sessionTs && <PostMeetingWarnings warnings={regenWarnings} />}
                    <div>
                      {/* 他の議事録化が走っている間は開始できない（1 プロジェクト 1 ジョブ）。
                          押しても無視されるより、押せないことを見せる。 */}
                      <Button
                        onClick={() => startRegenerate(selectedRecording)}
                        disabled={!projectPath || minutesJob?.status === "running" || processing(selectedLive)}
                        className="gap-2"
                      >
                        <Sparkles className="size-4" />
                        {regenTs === selectedRecording.sessionTs && regenError ? uiT("議事録化を再試行") : uiT("議事録化を実行")}
                      </Button>
                    </div>
                  </>
                )}
                <div>
                  <p className="mb-1 text-xs font-medium text-muted-foreground">{uiT("トランスクリプト（先頭抜粋）")}</p>
                  <pre className="max-h-[50vh] overflow-y-auto whitespace-pre-wrap rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                    {selectedRecording.preview ||
                      (selectedRecording.audioFile
                        ? uiT("（音声のみの録音: {{value0}}。議事録化の実行時に文字起こしされます）", { value0: selectedRecording.audioFile })
                        : uiT("（トランスクリプトが空です）"))}
                  </pre>
                </div>
              </div>
            </ScrollViewport>
          </div>
        ) : (
          <ScrollViewport className="flex min-w-0 flex-1 flex-col px-4 py-4">
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-4">
              {!railOpen && (
                <PaneToggle paneId="minutes-list" className="-mb-1 h-8 w-8 self-start" title={uiT("議事録リストを開く")} />
              )}
              <div className="flex items-center gap-2">
                <Avatar className="shrink-0 bg-transparent">
                  <AgentAvatarImage kind="meeting" />
                  <AvatarFallback className="bg-transparent">{AGENT_DOG.meeting.slice(0, 1)}</AvatarFallback>
                </Avatar>
                <h2 className="font-semibold text-lg">
                  {uiT(AGENT_LABEL.meeting)} {uiT(AGENT_DOG.meeting)}
                </h2>
                <ModelBadge agent="meeting" />
              </div>

              <BackgroundMeetings meetings={otherSessions} onOpen={setOpenedMeetingId} />

              {!activeProject?.path && (
                <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                  {uiT("左のサイドバーからプロジェクトを選択すると開始できます。")}</p>
              )}

              {/* setup 未完了はタブごと殺さず、ここに inline で進捗を出す（#1009 の構造的解） */}
              {!setupReady && (setupPhase === "failed" ? (
                <Notice>{uiT("音声認識アセットのセットアップに失敗しました。再起動して再試行してください。")}</Notice>
              ) : (
                <div className="flex items-start gap-2 rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                  <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin" />
                  <span>{uiT("音声認識アセットを準備中です（初回のみ）。完了すると開始できます。")}</span>
                </div>
              ))}

              {statusLine && (
                <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">{renderUiMessage(statusLine)}</p>
              )}

              {/* 会議の開始（Listen 即起動 / URL + Join） */}
              <div className="isolate flex flex-col gap-3 rounded-2xl border border-border p-4">
                <SkillLaunchButton
                  tone="primary"
                  icon={Mic}
                  title={uiT("この場の会議を聴く")}
                  hint={uiT("マイクとスピーカー音声を聞いて議事録作成します")}
                  onClick={(event) => requestStart(event.currentTarget)}
                  disabled={!canStart}
                  className="min-h-16 px-4"
                />
                <div className="flex items-center gap-2">
                  <div className="h-px flex-1 bg-border" />
                  <span className="text-[10px] text-muted-foreground">{uiT("または")}</span>
                  <div className="h-px flex-1 bg-border" />
                </div>
                {/* 会議 URL と参加ボタンは 1 つの枠にまとめる（#3159）。「この場の会議を聴く」と同じ
                    「会議を始める」操作のもう 1 つの入口なので、URL があるときは同じ塗りつぶしにする。 */}
                <div className="flex overflow-hidden rounded-md border border-input transition-[color,box-shadow] focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/50">
                  <Input
                    value={joinUrl}
                    onChange={(e) => setJoinUrl(e.target.value)}
                    placeholder={uiT("会議 URL を貼り付け…")}
                    className="h-9 flex-1 rounded-none border-0 text-sm shadow-none focus-visible:ring-0"
                    aria-label={uiT("会議URL")}
                />
                  <Tooltip>
                    <TooltipTrigger asChild>
                      {/* 押せないボタンはマウスを受け取らない（disabled:pointer-events-none）ので、理由の表示は外側の span が受ける */}
                      <span className="flex shrink-0" tabIndex={joinUnsupported ? 0 : -1}>
                        <SkillLaunchButton
                          density="compact"
                          tone={joinTarget && !joinUnsupported ? "primary" : "default"}
                          icon={Link2}
                          title={uiT("オンラインで参加")}
                          onClick={(event) => requestStart(event.currentTarget, joinTarget)}
                          disabled={!canStart || !joinTarget || joinUnsupported}
                          className={cn("w-auto shrink-0 rounded-none", (!joinTarget || joinUnsupported) && "bg-muted")}
                        />
                      </span>
                    </TooltipTrigger>
                    {joinUnsupported && <TooltipContent>{uiT("この URL には対応していません。対応: Teams / Google Meet")}</TooltipContent>}
                  </Tooltip>
                </div>
                {/* 聴取言語の選択（#1732）。選んだ値が `--lang` として listen / join へ渡る。
                    既定は日本語＝従来挙動で、英語会議のときだけ English に切り替える。
                    会議ごとに決めるものなので畳まずに置く（#3159）。開始前カード内なので、操作は開始前に限られる。 */}
                <div className="h-px bg-border" />
                <div className="flex items-center gap-3 px-3 py-2">
                  <Languages className="size-4 shrink-0 text-muted-foreground" />
                  <span className="flex flex-1 flex-col gap-0.5">
                    <span className="font-medium text-sm">{uiT("聴取する言語")}</span>
                    <span className="text-[10px] text-muted-foreground">
                      {uiT(languageOption?.hint ?? "")}
                    </span>
                  </span>
                  <div role="group" aria-label={uiT("聴取する言語")} className="flex shrink-0 gap-0.5 rounded-lg bg-muted p-0.5">
                    {LANGUAGE_OPTIONS.map(({ value, label }) => (
                      <Button
                        key={value}
                        onClick={() => setLanguage(value)}
                        aria-pressed={language === value}
                        variant="ghost"
                        size="sm"
                        className={cn(
                          "h-7 rounded-md px-2.5 text-xs",
                          language === value ? "bg-background shadow-sm" : "text-muted-foreground"
                        )}
                      >
                        {uiT(label)}
                      </Button>
                    ))}
                  </div>
                </div>
                <ShepherdTranscriptionSetting repoRoot={REPO_ROOT} onBusyChange={setDelayedSettingBusy} />
              </div>

              {projectPath && reactMentions && projectMentions?.watch && (
                <MentionWatchBar watch={projectMentions.watch}
                  instant={reactMentions.instant.includes(projectPath)}
                  onInstantChange={(on) => reactMentions.setInstant(projectPath, on)}
                  onStop={() => reactMentions.setStopped(projectPath, true)}
                  onResume={() => reactMentions.setStopped(projectPath, false)} />
              )}

              {/* 補助アクション（過去の議事録は左レールへ移設済み） */}
              <section aria-labelledby="shepherd-suggestions-heading">
                <h3 id="shepherd-suggestions-heading" className="px-2 pb-2 text-sm font-medium">
                  {uiT("おすすめ操作")}</h3>
                <ul aria-label={uiT("おすすめ操作一覧")} className="flex flex-col gap-1">
                  <li>
                    <SkillLaunchButton
                      icon={leadRunning ? Loader2 : ClipboardList}
                      iconClassName={leadRunning ? "animate-spin" : undefined}
                      title={leadRunning ? uiT("準備中…") : uiT("次回会議の準備")}
                      onClick={runLead}
                      disabled={!activeProject?.path || leadRunning}
                  />
                  </li>
                  {/* 外部の記録から議事録を作成（#1294→#1298 で左レールから移設）: shepherd が
                      稼働しなかった会議のフォールバック導線。中央を取り込みビューへ切り替える。 */}
                  <li>
                    <SkillLaunchButton
                      icon={FileUp}
                      title={uiT("外部の記録から議事録を作成")}
                      onClick={openImport}
                      disabled={!activeProject?.path}
                  />
                  </li>
                  {/* チャットから議事録を作成（#164）。押すとすぐ始まる。動いている・結果を閉じていないときは、その表示を開く。 */}
                  {(canFetchChat || chatRun) && (
                    <li>
                      <SkillLaunchButton
                        icon={chatRunning ? Loader2 : MessagesSquare}
                        iconClassName={chatRunning ? "animate-spin" : undefined}
                        title={
                          chatRunning
                            ? uiT("チャットから議事録を作成中")
                            : chatRun ? uiT("チャットの議事録の結果を見る") : uiT("チャットから議事録を作成")
                        }
                        onClick={chatRun ? () => setMakerView("chat") : startChatMinutes}
                        disabled={!activeProject?.path || (!chatRun && minutesJob?.status === "running")}
                      />
                    </li>
                  )}
                </ul>
              </section>
            </div>
          </ScrollViewport>
        )}

        {leaderDoc != null && (
          <MarkdownPreviewDialog relPath="1_Communication/LEADER.md" title={uiT("LEADER.md（次回会議の準備）")}
            content={leaderDoc} open readOnly source="shepherd-lead"
            onOpenChange={(open) => !open && setLeaderDoc(null)} />
        )}

        <AlertDialog open={startIsCurrent} onOpenChange={(open) => !open && setConfirmStart(null)}>
          <AlertDialogContent onCloseAutoFocus={(event) => {
            if (startTrigger.current?.isConnected) {
              event.preventDefault()
              startTrigger.current.focus()
            }
          }}>
            <AlertDialogHeader>
              <AlertDialogTitle className="break-all">{uiT("「{{name}}」フォルダでの聞き取りを開始して良いですか？", {
                name: confirmStart?.options.projectDir.split(/[\\/]/).filter(Boolean).at(-1) ?? confirmStart?.options.projectDir,
              })}</AlertDialogTitle>
              <AlertDialogDescription>
                <span className="block break-all">{confirmStart?.options.projectDir}</span>
                {liveSession && uiT("「{{name}}」の聞き取りを終了します。議事録の生成はバックグラウンドで続きます。", { name: liveSession.projectName })}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>{uiT("キャンセル")}</AlertDialogCancel>
              <AlertDialogAction onClick={acceptStart}>{liveSession ? uiT("終了してこのプロジェクトで開始") : uiT("聞き取りを開始")}</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </div>
    )
  }

  // --- failed ---------------------------------------------------------------
  if (session.phase === "failed") {
    return (
      <ScrollViewport className="flex h-full min-h-0 w-full flex-col items-center px-6 py-6">
        <div className="flex w-full max-w-2xl flex-col gap-4">
          <Notice>
            {renderUiMessage(session.errorMsg ?? "")}
          </Notice>
          <div>
            <Button variant="outline" size="sm" onClick={() => clearMeeting(session)} className="text-xs">
              {uiT("スタンバイに戻る")}</Button>
          </div>
        </div>
      </ScrollViewport>
    )
  }

  // --- post-meeting ----------------------------------------------------------
  if (session.phase === "post") {
    return (
      <div className="relative flex h-full min-h-0 w-full flex-col">
      <MentionPendingLine mentions={mentions} onOpen={openReview} />
      <ScrollViewport className="flex min-h-0 w-full flex-1 flex-col items-center px-6 py-6">
        <div className="flex w-full max-w-2xl flex-col gap-4">
          <div className="rounded-md border border-border bg-muted/40 px-3 py-3 text-sm">
            <p className="font-medium">{uiT('会議後の処理')}</p>
            <ol className="mt-2 space-y-1 text-xs text-muted-foreground">
              {(['recording', 'transcription', 'minutes'] as const).map((step, index) => (
                <li key={step} className={cn(session.postStep === step && !session.errorMsg && 'font-medium text-foreground')}>
                  {index + 1}. {uiT(POST_STEP_LABELS[step])}
                  {session.postStep === step && !session.errorMsg && <Loader2 className="ml-2 inline size-3 animate-spin" />}
                  {step === 'transcription' && session.postStep === 'transcription' && session.postProgress && (
                    <TranscriptionProgress progress={session.postProgress} />
                  )}
                </li>
              ))}
            </ol>
          </div>
          {session.errorMsg && (
            <Notice>
              {renderUiMessage(session.errorMsg ?? "")}
            </Notice>
          )}
          {session.errorMsg && <p className="text-xs text-muted-foreground">{uiT('録音が残っている場合は、スタンバイの「未議事録の記録」から議事録化を再実行できます。')}</p>}
          {/* 成果物ステップ（slack/pdf）の soft-fail（#2204）。議事録の完了表示とは独立に見せる
              — run 自体は失敗扱いにしていないので、上の errorMsg（失敗終端）とは別の行に出す。 */}
          <PostMeetingWarnings warnings={session.warnings} />
          {session.minutes && (
            <>
              {session.minutes.path && (
                <p className="text-xs text-muted-foreground">{uiT("保存先:") + " "}{session.minutes.path}</p>
              )}
              {(() => {
                const relPath = minutesRelPathIn(session.projectDir, session.minutes.path)
                const filename = session.minutes.path ? minutesFileName(session.minutes.path) : "議事録"
                // 保存先を特定できない議事録（プロジェクト外 / パス不明）は所有者を置けないので、
                // ターンが返した本文を読み取り専用で見せる（#1466 の「保存できない表示では
                // 編集させない」）。
                return relPath ? (
                  <ProjectFileDoc projectDir={session.projectDir} relPath={relPath} filename={filename} />
                ) : (
                  <ReadOnlyMarkdownCard filename={filename} content={session.minutes.text} />
                )
              })()}
            </>
          )}
          <div className="flex items-center gap-2">
            {/* 処理中は「戻る」で聴取を始める画面へ戻れる（#3474）。後処理は止めずに札へ回す。
                処理が終わったら従来どおり「スタンバイに戻る」で畳む。 */}
            {session.processExited ? (
              <Button variant="outline" size="sm" onClick={() => clearMeeting(session)} className="text-xs">
                {uiT("スタンバイに戻る")}</Button>
            ) : (
              <Button variant="outline" size="sm" onClick={() => backFromMeeting(session)} className="gap-1 text-xs">
                <ArrowLeft className="size-3.5" />
                {uiT("戻る")}</Button>
            )}
            {/* 議事録生成が畳めないまま止まったときの唯一の出口（#1728）。停止は時間ベースの
                自動 kill を持たないので、押せる場所を必ず出す。 */}
            {!session.processExited && (
              <Button variant="destructive" size="sm" onClick={() => setConfirmKillPost(true)} className="text-xs">
                {uiT("強制終了")}</Button>
            )}
          </div>
        </div>

        <AlertDialog open={confirmKillPost} onOpenChange={setConfirmKillPost}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{uiT("議事録の生成を強制終了しますか？")}</AlertDialogTitle>
              <AlertDialogDescription>
                {uiT("生成中のシェパードをプロセスごと終了します。議事録は書きかけのまま失われ、通知先への投稿も行われません。生成が 1〜2 分を大きく超えて進まない場合の最終手段です。")}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>{uiT("キャンセル")}</AlertDialogCancel>
              <AlertDialogAction
                onClick={() => {
                  setConfirmKillPost(false)
                  killListen(session.id, "force_button")
                }}
              >
                {uiT("強制終了する")}</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </ScrollViewport>
      {/* 議事録が書けた後もプロセスが畳み終わるまでは終了処理中（#3361）。 */}
      {!session.processExited && !session.errorMsg && <MeetingProgressOverlay label="会議の終了処理中です" />}
      </div>
    )
  }

  // --- live ------------------------------------------------------------------
  const statusBadge =
    session.liveStatus === "starting"
      ? { label: "起動中", dot: "bg-amber-500" }
      : Object.entries(session.audioInputs ?? {}).some(([source, state]) =>
          (state === 'active' || state === 'silent') &&
          session.audioInputAt?.[source] !== undefined && inputClock - session.audioInputAt[source] <= AUDIO_STALL_MS)
        ? { label: "録音中", dot: "bg-emerald-500" }
        : { label: "入力確認中", dot: "bg-amber-500" }
  const audioIndicators = Object.entries(session.audioInputs ?? {}).map(([source, state]) => ({
    source,
    state: audioIndicatorState(state, session.audioInputAt?.[source], inputClock),
  }))

  return (
    <div className="relative flex h-full min-h-0 w-full flex-col">
      {/* ヘッダ: 状態・経過・議事録・終了 */}
      <div className="flex shrink-0 items-center gap-3 border-b border-border px-4 py-2">
        <span className="flex items-center gap-1.5 text-xs font-medium">
          <span className={cn("size-2 rounded-full", statusBadge.dot, audioIndicators.some((i) => i.state === 'active') && "animate-pulse")} />
          {uiT(statusBadge.label)}
        </span>
        <ElapsedClock startedAt={session.startedAt} />
        <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
          {renderUiMessage(session.errorMsg ?? session.statusLine ?? activeProject?.name ?? "")}
        </span>
        <Button variant="outline" size="sm" onClick={() => setMinutesOpen(true)} className="h-7 gap-1 text-xs">
          <BookOpen className="size-3.5" />
          {uiT("議事録")}</Button>
        {session.stopRequested ? (
          <>
            {/* 「終了」直後から戻れる（#3474）。録音の確定と後処理は止めずに札へ回す。 */}
            <Button variant="outline" size="sm" onClick={() => backFromMeeting(session)} className="h-7 gap-1 text-xs">
              <ArrowLeft className="size-3.5" />
              {uiT("戻る")}</Button>
            <Button variant="destructive" size="sm" onClick={() => killListen(session.id, "force_button")} className="h-7 gap-1 text-xs">
              {uiT("強制終了")}</Button>
          </>
        ) : (
          <Button variant="destructive" size="sm" onClick={() => stopListen(session.id, "end_button")} className="h-7 gap-1 text-xs">
            <Square className="size-3 fill-current" />
            {uiT("終了")}</Button>
        )}
      </div>

      <MentionPendingLine mentions={mentions} onOpen={openReview} />

      {otherSessions.length > 0 && (
        <div className="shrink-0 border-b border-border px-4 py-2">
          <BackgroundMeetings meetings={otherSessions} onOpen={setOpenedMeetingId} />
        </div>
      )}

      <div className="shrink-0 border-b border-border bg-muted/20 px-4 py-2 text-xs" aria-label={uiT('会議の状態')}>
        <p className="font-medium">{uiT('録音')} <span className="font-normal text-muted-foreground">{uiT('音声入力の状態です。発話内容の正確さは終了後の文字起こしで確認してください。')}</span></p>
        <div className="mt-1.5 flex flex-wrap gap-2">
          {audioIndicators.map(({ source, state }) => {
            const name = uiT(audioSourceLabel(source))
            const label = uiT(AUDIO_INDICATOR[state].label)
            const Icon = source === 'onsite' ? Mic : MonitorSpeaker
            const target = session.audioTargets?.[source]
            const targetLabel = target ? audioTargetLabel(target) : null
            const targetText = targetLabel ? `${uiT('録音対象')}: ${targetLabel}` : undefined
            return (
              <Badge key={source} variant="outline" role="img" data-state={state}
                aria-label={targetText ? `${name}: ${label} (${targetText})` : `${name}: ${label}`}
                title={targetText}
                className={cn("h-6 gap-1.5 font-normal [&>svg]:size-3.5", AUDIO_INDICATOR[state].tone)}>
                <Icon />
                <span className="font-medium">{name}</span>
                <span className="flex h-3 items-end gap-px">
                  {[0, 1, 2].map((bar) => (
                    <span key={bar}
                      className={cn("h-full w-0.5 origin-bottom rounded-full bg-current", state === 'active' ? "motion-safe:animate-audio-bar" : "scale-y-[0.3] opacity-50")}
                      style={state === 'active' ? { animationDelay: `${bar * 0.18}s` } : undefined} />
                  ))}
                </span>
                <span>{label}</span>
                {targetLabel && <span data-testid={`audio-target-${source}`} className="max-w-48 truncate opacity-80">· {targetLabel}</span>}
              </Badge>
            )
          })}
        </div>
        <div className="mt-1 space-y-1">
          {Object.entries(session.audioFailures ?? {}).map(([source, reason]) => (
            <Notice key={source} role="alert">
              {renderUiMessage(uiMessage("{{value0}}を取得できていません: {{value1}}", { value0: uiT(audioSourceLabel(source)), value1: reason }))}
            </Notice>
          ))}
          {audioIndicators.filter(({ state }) => state === 'missing').map(({ source }) => (
            <div key={`missing-${source}`} data-testid={`audio-missing-${source}`}>
              <Notice role="alert">{renderUiMessage(audioMissingMessage(session.audioTargets?.[source] ?? { mode: 'process', name: null }))}</Notice>
            </div>
          ))}
        </div>
      </div>

      {/* 会議の論点（pre-meeting）。会議中の助言は #3185 で無くなり、下はバックヤードチャットだけ。 */}
      <ScrollViewport className="min-h-0 flex-1 px-4 py-3">
        {session.rootQuestion && (
          <p className="mb-3 rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            {uiT("論点:") + " "}{session.rootQuestion}
          </p>
        )}
      </ScrollViewport>

      <ShepherdLiveChat key={session.id} session={session} />

      <MinutesDialog open={minutesOpen} onOpenChange={setMinutesOpen} projectDir={activeProject?.path} />
      {/* ヘッダの終了・強制終了・議事録・チャットは重ねた見出しの下でも押せる（#3361）。
          開始処理中は最初の音声が届くまで（#3442）。取得失敗は liveStatus を動かさないので、
          失敗の欄を隠して出しっぱなしにしないよう、失敗があれば出さない。 */}
      {!session.errorMsg && (session.stopRequested
        ? <MeetingProgressOverlay label="会議の終了処理中です" />
        : session.liveStatus === "starting" && Object.keys(session.audioFailures ?? {}).length === 0 &&
          <MeetingProgressOverlay label="会議の開始処理中です" />)}
    </div>
  )
  })()

  return (
    <>
      {phaseContent}
      {projectPath && reactMentions && (
        <MentionReviewDialog open={reviewOpen} onOpenChange={(open) => { if (!open) setReviewing(null) }}
          recording={session?.phase === "live"} mentions={mentions} unreadable={projectMentions?.unreadable} selectedId={reviewMention?.id} onSelect={openReview}>
          {reviewMention && (
            <MentionReview key={reviewMention.id} mention={reviewMention} error={projectMentions?.errors[reviewMention.id]}
              text={mentionEdits[`${projectPath}::${reviewMention.id}`] ?? reviewMention.answer ?? ""}
              onTextChange={(text) => setMentionEdits((prev) => ({ ...prev, [`${projectPath}::${reviewMention.id}`]: text }))}
              onAction={(action, text) => reactMentions.act(projectPath, reviewMention, action, text)}
              onOpenSource={setMentionSource} />
          )}
        </MentionReviewDialog>
      )}
      {projectPath && mentionSource && (
        <MarkdownPreviewDialog projectDir={projectPath} relPath={mentionSource} open readOnly source="mention-source"
          onOpenChange={(open) => { if (!open) setMentionSource(null) }} />
      )}
      {preview && (
        <MarkdownPreviewDialog
          projectDir={preview.projectDir}
          relPath={preview.relPath}
          file={preview.file}
          missingMessage={preview.missingMessage ? uiT(preview.missingMessage) : undefined}
          open
          onOpenChange={(next) => { if (!next) close() }}
          source="shepherd-minutes"
          onEscapeKeyDown={(event) => {
            if (!avatarActive || !openedChat?.thinking || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
            event.preventDefault()
            if (stoppedCorrectionEscape.current) return
            stoppedCorrectionEscape.current = true
            preview.cancel()
          }}
          aside={<MinutesCorrectChat {...preview.correction} />}
        />
      )}
    </>
  )
}
