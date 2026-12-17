import { useState } from "react"
import { ArrowRight, AtSign, Check, CircleHelp, CircleSlash, FileText, Loader2, Send, TriangleAlert, X, Zap } from "lucide-react"

import { AGENTS } from "@/components/ai-agent/agents"
import { Notice } from "@/components/ai-agent/notice"
import { StatusNote } from "@/components/ai-agent/status-note"
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import type { MentionWatch } from "@/hooks/useReactMentions"
import { mentionText, needsUser, type Mention, type MentionAction, type MentionAuto, type MentionStatus } from "@/lib/react-mentions"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import type { UiMessageKey, UiText } from "@/lib/ui-message"
import { cn } from "@/lib/utils"

// チャットのメンションへの下書きの確認（#177 第 4 段）。どの犬の下書きも同じ部品で出す（犬の名前は行の `dog` から引く）。

const STATUS_LABEL: Record<MentionStatus, UiMessageKey> = {
  waiting: "順番待ち",
  answering: "下書きを作成中",
  draft: "下書きあり",
  sending: "送信中",
  sent: "送信済み",
  unconfirmed: "送れたか要確認",
  failed: "下書きを作れず",
  discarded: "返信しない",
}

/** 即時返答にしていたが、自動では送らずに確認に回した理由。 */
const HELD_REASON: Record<Exclude<MentionAuto, "sent">, UiMessageKey> = {
  before_switch: "すぐ返信にする前か、doggies を閉じていた間に届いたメンションです。",
  too_late: "メンションから 10 分を過ぎてから、下書きができました。",
  connection_changed: "チャットの宛先が、すぐ返信にしたときと変わったか、確かめられませんでした。",
  checks_failed: "送る前の検査で止めました。下書きの文を確かめてください。",
  send_failed: "送れませんでした。確かめてから送ってください。",
  mode_changed: "下書きを作っている間に、返し方を切り替えました。",
  stopped: "下書きができた後に、メンションの見張りを止めました。",
}
const isHeld = (m: Mention): boolean => m.status === "draft" && m.auto !== null && m.auto !== "sent"
const statusLabel = (m: Mention): UiMessageKey =>
  m.status === "sent" && m.auto === "sent" ? "自動で送信済み" : isHeld(m) ? "確認に回しました" : STATUS_LABEL[m.status]

const timeOf = (at: string) => new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
const firstLine = (m: Mention) => mentionText(m).split("\n")[0]

/** 返し方の切り替え。すぐ返信にするときだけ、何が起きるかを示してもう一度押してもらう。戻すときは聞かない。 */
function ReplyModeSwitch({ instant, onChange }: { instant: boolean; onChange: (instant: boolean) => void }) {
  const [asking, setAsking] = useState(false)
  return (
    <>
      <Tabs value={instant ? "instant" : "confirm"} activationMode="manual"
        onValueChange={(next) => (next === "instant" ? setAsking(true) : onChange(false))}>
        <TabsList aria-label={uiT("返し方")} className="h-8">
          <TabsTrigger value="confirm" className="px-3 text-xs">{uiT("確かめてから送る")}</TabsTrigger>
          <TabsTrigger value="instant" className="px-3 text-xs">{uiT("すぐ返信する")}</TabsTrigger>
        </TabsList>
      </Tabs>
      <AlertDialog open={asking} onOpenChange={setAsking}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{uiT("確かめずに、すぐ返信しますか？")}</AlertDialogTitle>
            <AlertDialogDescription>
              {uiT("自分がメンションすると、doggies が作った答えを確かめずにスレッドへ送ります。案件の資料の内容が、チャンネルの全員に見えます。社外の人がいるチャンネルでも同じです。")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <ul className="list-disc space-y-1.5 pl-5 text-sm text-muted-foreground">
            <li>{uiT("送るのは、切り替えた後に届いたメンションだけです。それより前や、doggies を閉じていた間・止めていた間のメンションは、下書きにして確認を待ちます。")}</li>
            <li>{uiT("メンションから 10 分を過ぎた物と、送る前の検査で止めた物も、送らずに下書きにします。")}</li>
            <li>{uiT("この端末の、この案件だけに効きます。")}</li>
          </ul>
          <AlertDialogFooter>
            <AlertDialogCancel>{uiT("キャンセル")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => onChange(true)}>{uiT("すぐ返信にする")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  )
}

/** watch が動いているかと、止める・再開する操作、返し方の切り替え（`onInstantChange` を渡したときだけ）。 */
export function MentionWatchBar({ watch, instant = false, onInstantChange, onStop, onResume, className }: {
  watch: MentionWatch
  /** 即時返答（確かめずに送る）にしている。 */
  instant?: boolean
  onInstantChange?: (instant: boolean) => void
  onStop: () => void
  onResume: () => void
  className?: string
}) {
  useUiTranslation()
  const stopped = watch.state === "stopped"
  const halted = stopped || (watch.state === "exited" && !watch.restarting)
  const title = (() => {
    switch (watch.state) {
      case "stopped": return uiT("メンションを見ていません")
      case "busy": return uiT("ほかで同じ案件のメンションを見ています")
      case "blocked": return uiT("設定が足りないので、メンションを見られません")
      case "retrying": return uiT("メンションを受け取れませんでした")
      case "exited": return uiT(watch.restarting ? "メンションの見張りが止まりました" : "メンションの見張りが続けて止まりました")
      default: return uiT(instant ? "メンションにすぐ返信しています" : "メンションを見ています")
    }
  })()
  const hint = (() => {
    switch (watch.state) {
      case "stopped": return uiT("再開すると、24 時間以内のメンションから下書きを作ります。")
      case "busy": return uiT("そちらが終わると、ここで見始めます。")
      case "retrying": return uiT("間隔を空けて、自動でもう一度試します。")
      case "exited": return uiT(watch.restarting ? "1 分後に、もう一度起動します。" : "「再開」を押すと、もう一度起動します。")
      case "watching": return uiT(instant
        ? "自分が送ったメンションに、確かめずにスレッドへ返信します。チャンネルの全員に見えます。"
        : "自分が送ったメンションに返信の下書きを作ります。「スレッドに送る」を押すまで投稿しません。")
      default: return null
    }
  })()
  return (
    <section aria-label={uiT("メンションの見張り")} className={cn("rounded-2xl border border-border px-4 py-3", className)}>
      <div className="flex items-start gap-2">
        {watch.state === "exited" || watch.state === "retrying" || watch.state === "blocked"
          ? <TriangleAlert className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
          : instant && watch.state === "watching"
            ? <Zap className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-400" />
            : <AtSign className="mt-0.5 size-4 shrink-0 text-muted-foreground" />}
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">{title}</p>
          {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
        </div>
        <Button variant="outline" size="sm" onClick={halted ? onResume : onStop} className="shrink-0 text-xs">
          {uiT(halted ? "再開" : "止める")}
        </Button>
      </div>
      {(watch.state === "blocked" || watch.state === "retrying") && (
        <div className="pt-2 pl-6 wrap-anywhere">
          <Notice role="alert">{renderUiMessage(watch.message)}</Notice>
        </div>
      )}
      {onInstantChange && <div className="pt-2 pl-6"><ReplyModeSwitch instant={instant} onChange={onInstantChange} /></div>}
    </section>
  )
}

function StatusIcon({ status }: { status: MentionStatus }) {
  const base = "size-4 shrink-0"
  switch (status) {
    case "answering":
    case "sending": return <Loader2 className={cn(base, "animate-spin")} />
    case "sent": return <Check className={cn(base, "opacity-70")} />
    case "unconfirmed": return <CircleHelp className={cn(base, "text-destructive")} />
    case "failed": return <TriangleAlert className={cn(base, "opacity-70")} />
    case "discarded": return <CircleSlash className={cn(base, "opacity-70")} />
    default: return <AtSign className={cn(base, "opacity-70")} />
  }
}

/** メンションの一覧。0 件で、読めなかったチャットも無ければ何も出さない。 */
export function MentionList({ mentions, unreadable = false, selectedId, onSelect, className }: {
  mentions: Mention[]
  /** 読めなかったチャットがある。一覧の上に知らせる（読めた分だけでは、確認を待っている行が欠けているかもしれない）。 */
  unreadable?: boolean
  selectedId?: string
  onSelect: (id: string) => void
  className?: string
}) {
  useUiTranslation()
  if (mentions.length === 0 && !unreadable) return null
  const todo = mentions.filter(needsUser).length
  return (
    <section aria-label={uiT("メンション")} className={cn("mb-2 w-0 min-w-full border-b border-border pb-2", className)}>
      <h3 className="flex items-center gap-1.5 px-2 py-1 text-xs font-medium">
        {uiT("メンション")}
        {todo > 0 && <Badge aria-label={uiT("確認待ち {{count}} 件", { count: todo })} className="h-4 min-w-4 px-1 text-[10px]">{todo}</Badge>}
      </h3>
      {unreadable && (
        <p role="status" className="px-2 py-1 text-[11px] text-destructive">
          {uiT("読めなかったチャットがあります。そのチャットのメンションは出ていません。")}
        </p>
      )}
      <ul>
        {mentions.map((m) => {
          const selected = m.id === selectedId
          return (
            <li key={m.id}>
              <button
                type="button"
                aria-current={selected ? "page" : undefined}
                onClick={() => onSelect(m.id)}
                title={mentionText(m)}
                className={cn("flex w-full items-start gap-2 rounded-md px-2 py-2 text-left text-xs",
                  selected ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/50")}
              >
                <StatusIcon status={m.status} />
                <span className="min-w-0 flex-1">
                  <span className={cn("block truncate", needsUser(m) && "font-medium text-foreground")}>{firstLine(m)}</span>
                  <span className="block truncate text-[11px]">
                    {timeOf(m.at)}・<span className={cn(m.status === "unconfirmed" && "text-destructive")}>{uiT(statusLabel(m))}</span>
                  </span>
                </span>
              </button>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

/** 会議中・会議の後の処理中に出す 1 行。確認待ちの件数と一番新しい依頼。確認待ちが無ければ出さない。 */
export function MentionPendingLine({ mentions, onOpen }: { mentions: Mention[]; onOpen: (id: string) => void }) {
  useUiTranslation()
  const todo = mentions.filter(needsUser)
  if (todo.length === 0) return null
  // 一覧は新しい順
  const latest = todo[0]
  return (
    <button type="button" onClick={() => onOpen(latest.id)}
      className="flex w-full shrink-0 items-center gap-2 border-b border-border px-4 py-2 text-left text-xs hover:bg-accent/50">
      <AtSign className="size-4 shrink-0 text-muted-foreground" />
      <span className="font-medium">{uiT("確認待ちのメンション")}</span>
      <Badge className="h-4 min-w-4 px-1 text-[10px]">{todo.length}</Badge>
      <span className="min-w-0 flex-1 truncate text-muted-foreground">{firstLine(latest)}</span>
      <span className="flex shrink-0 items-center gap-1 text-muted-foreground">{uiT("確かめる")}<ArrowRight className="size-3.5" /></span>
    </button>
  )
}

const LABEL = "text-xs font-medium text-muted-foreground"

/** 答えを作った犬の名前（タブと同じ呼び名）。案内の文や知らない犬は null。 */
function dogName(dog: string | null): string | null {
  const agent = dog ? AGENTS.find((a) => a.dogId === dog) : undefined
  return agent ? uiT(agent.dog) : null
}

/** メンション 1 件の確認。押したときに見えている文をそのまま渡す。直しかけの文は、閉じても消えないように画面が持つ。 */
export function MentionReview({ mention, text, onTextChange, error, onAction, onOpenSource }: {
  mention: Mention
  text: string
  onTextChange: (text: string) => void
  /** 送る・片付けるが行われなかった理由（CLI の文）。 */
  error?: UiText
  onAction: (action: MentionAction, text: string) => void
  onOpenSource: (relPath: string) => void
}) {
  useUiTranslation()
  const { status } = mention
  const settled = status === "sent" || status === "unconfirmed" || status === "sending"
  const shown = settled ? mention.sent_text ?? mention.answer : mention.answer
  const dog = dogName(mention.dog)
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pt-3 pb-4">
        <div className="mx-auto w-full max-w-3xl space-y-5">
          <section className="space-y-1.5">
            <h3 className={LABEL}>{uiT("元のメンション")}</h3>
            <div className="rounded-xl bg-muted/60 px-4 py-3">
              <p className="text-sm whitespace-pre-wrap wrap-anywhere">{mentionText(mention)}</p>
              <p className="pt-1.5 text-xs text-muted-foreground">
                {mention.connector}・{timeOf(mention.at)}
                {mention.thread_messages > 1 && <>・{uiT("スレッドの {{count}} 件の発言も読みました", { count: mention.thread_messages })}</>}
              </p>
            </div>
          </section>

          {status === "waiting" && <StatusNote tone="muted" role="status">{uiT("順番に下書きを作ります。")}</StatusNote>}
          {status === "answering" && (
            <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />{uiT("案件の資料を読んで、下書きを作っています…")}
            </p>
          )}
          {status === "failed" && <Notice>{uiT("下書きを作れませんでした。チャットで直接返信してください。")}</Notice>}
          {isHeld(mention) && (
            <StatusNote tone="muted" role="status">
              {uiT("自動では送らず、確認に回しました。")}{uiT(HELD_REASON[mention.auto as Exclude<MentionAuto, "sent">])}
            </StatusNote>
          )}

          {mention.question && (
            <section className="space-y-1.5">
              <h3 className={LABEL}>{dog ? uiT("{{dog}}が読み取った質問", { dog }) : uiT("読み取った質問")}</h3>
              <p className="text-sm wrap-anywhere">{mention.question}</p>
            </section>
          )}

          {mention.thread_notes.length > 0 && (
            <section className="space-y-1.5">
              <h3 className={LABEL}>{uiT("参考にしたスレッドの話")}</h3>
              <ul className="list-disc space-y-1 pl-5 text-sm wrap-anywhere">
                {mention.thread_notes.map((note, i) => <li key={i}>{note}</li>)}
              </ul>
            </section>
          )}

          {status === "draft" ? (
            <section className="space-y-1.5">
              <label htmlFor={`reply-${mention.id}`} className={cn(LABEL, "block")}>{uiT("返信の下書き（直せます）")}</label>
              <Textarea id={`reply-${mention.id}`} value={text} onChange={(e) => onTextChange(e.target.value)} className="min-h-32" />
            </section>
          ) : shown && (
            <section className="space-y-1.5">
              <h3 className={LABEL}>{uiT(status === "sent" ? (mention.auto === "sent" ? "自動で送った返信" : "送った返信") : status === "discarded" ? "送らなかった下書き" : status === "sending" ? "送っている返信" : "送ろうとした返信")}</h3>
              <p className="rounded-xl border border-border px-4 py-3 text-sm whitespace-pre-wrap wrap-anywhere">{shown}</p>
            </section>
          )}

          {mention.sources.length > 0 && (
            <section className="space-y-1.5">
              <h3 className={LABEL}>{uiT("根拠にしたファイル")}</h3>
              <ul className="flex flex-col gap-1">
                {mention.sources.map((path) => (
                  <li key={path}>
                    <button type="button" onClick={() => onOpenSource(path)} title={path} disabled={!path.toLowerCase().endsWith(".md")}
                      className="flex w-full items-center gap-2 rounded-md border border-border px-3 py-2 text-left text-sm enabled:hover:bg-accent/50">
                      <FileText className="size-4 shrink-0 text-muted-foreground" />
                      <span className="min-w-0 truncate">{path}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      </div>

      {(status === "draft" || status === "sending" || status === "unconfirmed" || status === "failed") && (
        <div className="shrink-0 border-t border-border px-4 py-3">
          <div className="mx-auto w-full max-w-3xl space-y-2">
            {error && <Notice role="alert">{renderUiMessage(error)}</Notice>}
            {status === "unconfirmed" && (
              <Notice role="alert">{uiT("送れたか分かりません。チャットのスレッドを見て、返信が届いているか確かめてください。")}</Notice>
            )}
            <div className="flex flex-wrap items-center gap-2">
              {status === "draft" && <>
                <Button onClick={() => onAction("send", text)} disabled={!text.trim()} className="gap-1.5"><Send className="size-4" />{uiT("スレッドに送る")}</Button>
                <Button variant="ghost" onClick={() => onAction("discard", "")}>{uiT("返信しない")}</Button>
              </>}
              {status === "sending" && <Button disabled className="gap-1.5"><Loader2 className="size-4 animate-spin" />{uiT("送っています…")}</Button>}
              {status === "unconfirmed" && <>
                <Button variant="outline" onClick={() => onAction("delivered", "")}>{uiT("届いていた")}</Button>
                <Button variant="outline" onClick={() => onAction("resend", shown ?? "")}>{uiT("届いていないので、もう一度送る")}</Button>
              </>}
              {status === "failed" && <Button variant="outline" onClick={() => onAction("discard", "")}>{uiT("片付ける")}</Button>}
            </div>
            {status === "draft" && <p className="text-xs text-muted-foreground">{uiT("自分への @ を付けて送ります。チャンネルの全員に見えます。")}</p>}
          </div>
        </div>
      )}
    </div>
  )
}

/**
 * 確認を今の画面の上に重ねて開く。会議中でも録音を止めない（開閉は描画だけで、会議のプロセスには触らない）。
 * `recording` なら、録音が続いていることを見出しに出す。
 */
export function MentionReviewDialog({ open, onOpenChange, recording, mentions, unreadable, selectedId, onSelect, children }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  recording: boolean
  mentions: Mention[]
  unreadable?: boolean
  selectedId?: string
  onSelect: (id: string) => void
  /** 選んだメンションの確認（MentionReview）。 */
  children: React.ReactNode
}) {
  useUiTranslation()
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showCloseButton={false} className="flex h-[86vh] flex-col gap-0 p-0 sm:max-w-3xl">
        <DialogHeader className="border-b border-border px-4 py-3">
          <DialogTitle className="flex items-center gap-2 text-base">
            <AtSign className="size-4" />
            {uiT("メンションの確認")}
            {recording && (
              <span className="flex items-center gap-1.5 text-xs font-normal text-muted-foreground">
                <span className="size-2 rounded-full bg-emerald-500" />{uiT("録音は続いています")}
              </span>
            )}
            <Button variant="ghost" size="icon-sm" className="ml-auto" aria-label={uiT("閉じる")} onClick={() => onOpenChange(false)}>
              <X className="size-4" />
            </Button>
          </DialogTitle>
          <DialogDescription className="sr-only">{uiT("下書きを確かめて、直して送るか、送らずに片付けます。")}</DialogDescription>
        </DialogHeader>
        <div className="flex min-h-0 flex-1">
          <div className="w-52 shrink-0 overflow-y-auto border-r border-border p-2">
            <MentionList mentions={mentions} unreadable={unreadable} selectedId={selectedId} onSelect={onSelect} className="border-b-0" />
          </div>
          <div className="flex min-h-0 min-w-0 flex-1">
            {children ?? <p className="p-4 text-sm text-muted-foreground">{uiT("左の一覧からメンションを選んでください。")}</p>}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
