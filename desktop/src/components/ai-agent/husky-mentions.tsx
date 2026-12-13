import { AtSign, Check, CircleHelp, CircleSlash, FileText, Loader2, Send, TriangleAlert } from "lucide-react"

import { Notice } from "@/components/ai-agent/notice"
import { StatusNote } from "@/components/ai-agent/status-note"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import type { MentionWatch } from "@/hooks/useHuskyMentions"
import { mentionText, needsUser, type Mention, type MentionAction, type MentionStatus } from "@/lib/husky-mentions"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import type { UiMessageKey, UiText } from "@/lib/ui-message"
import { cn } from "@/lib/utils"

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

const timeOf = (at: string) => new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })

/** 見回りをしているかと、止める・再開する操作。 */
export function MentionWatchBar({ watch, onStop, onResume, onRetry, className }: {
  watch: MentionWatch
  onStop: () => void
  onResume: () => void
  onRetry: () => void
  className?: string
}) {
  useUiTranslation()
  const stopped = watch.state === "stopped"
  const failing = watch.state === "blocked" || watch.state === "retrying"
  return (
    <section aria-label={uiT("メンションの見回り")} className={cn("rounded-xl border border-border px-4 py-2.5", className)}>
      <div className="flex items-center gap-2">
        <AtSign className="size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium">
            {uiT(stopped ? "メンションを見ていません"
              : watch.state === "blocked" ? "設定が足りないので、メンションを見られません"
              : watch.state === "retrying" ? "メンションの処理に失敗しました"
              : "メンションを見ています・確認モード")}
          </p>
          {(watch.state === "watching" || stopped) && (
            <p className="text-xs text-muted-foreground">
              {uiT(stopped ? "再開すると、24 時間以内のメンションから下書きを作ります。" : "自分が送ったメンションに返信の下書きを作ります。「スレッドに送る」を押すまで投稿しません。")}
            </p>
          )}
        </div>
        {failing && <Button variant="outline" size="sm" onClick={onRetry} className="shrink-0 text-xs">{uiT("もう一度試す")}</Button>}
        <Button variant={failing ? "ghost" : "outline"} size="sm" onClick={stopped ? onResume : onStop} className="shrink-0 text-xs">
          {uiT(stopped ? "再開" : "止める")}
        </Button>
      </div>
      {(watch.state === "blocked" || watch.state === "retrying") && (
        <div className="space-y-1 pt-2 pl-6 wrap-anywhere">
          <Notice role="alert">{renderUiMessage(watch.message)}</Notice>
          {watch.state === "retrying" && <p className="text-xs text-muted-foreground">{uiT("間隔を空けて、自動でもう一度試します。")}</p>}
        </div>
      )}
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

/** 会話リストの上に出すメンションの一覧。0 件なら何も出さない。 */
export function MentionList({ mentions, selectedId, onSelect }: { mentions: Mention[]; selectedId?: string; onSelect: (id: string) => void }) {
  useUiTranslation()
  if (mentions.length === 0) return null
  const todo = mentions.filter(needsUser).length
  return (
    <section aria-label={uiT("メンション")} className="mb-2 w-0 min-w-full border-b border-border pb-2">
      <h3 className="flex items-center gap-1.5 px-2 py-1 text-xs font-medium">
        {uiT("メンション")}
        {todo > 0 && <Badge aria-label={uiT("確認待ち {{count}} 件", { count: todo })} className="h-4 min-w-4 px-1 text-[10px]">{todo}</Badge>}
      </h3>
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
                  <span className={cn("block truncate", needsUser(m) && "font-medium text-foreground")}>{mentionText(m).split("\n")[0]}</span>
                  <span className="block truncate text-[11px]">
                    {timeOf(m.at)}・<span className={cn(m.status === "unconfirmed" && "text-destructive")}>{uiT(STATUS_LABEL[m.status])}</span>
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

const LABEL = "text-xs font-medium text-muted-foreground"

/** メンション 1 件の確認画面。押したときに見えている文をそのまま渡す。直しかけの文は、離れても消えないように画面が持つ。 */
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

          {mention.question && (
            <section className="space-y-1.5">
              <h3 className={LABEL}>{uiT("ハスキーが読み取った質問")}</h3>
              <p className="text-sm wrap-anywhere">{mention.question}</p>
            </section>
          )}

          {status === "draft" ? (
            <section className="space-y-1.5">
              <label htmlFor={`reply-${mention.id}`} className={cn(LABEL, "block")}>{uiT("返信の下書き（直せます）")}</label>
              <Textarea id={`reply-${mention.id}`} value={text} onChange={(e) => onTextChange(e.target.value)} className="min-h-32" />
            </section>
          ) : shown && (
            <section className="space-y-1.5">
              <h3 className={LABEL}>{uiT(status === "sent" ? "送った返信" : status === "discarded" ? "送らなかった下書き" : status === "sending" ? "送っている返信" : "送ろうとした返信")}</h3>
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
                <p className="text-xs text-muted-foreground">{uiT("チャンネルの全員に見えます。")}</p>
              </>}
              {status === "sending" && <Button disabled className="gap-1.5"><Loader2 className="size-4 animate-spin" />{uiT("送っています…")}</Button>}
              {status === "unconfirmed" && <>
                <Button variant="outline" onClick={() => onAction("delivered", "")}>{uiT("届いていた")}</Button>
                <Button variant="outline" onClick={() => onAction("resend", shown ?? "")}>{uiT("届いていないので、もう一度送る")}</Button>
              </>}
              {status === "failed" && <Button variant="outline" onClick={() => onAction("discard", "")}>{uiT("片付ける")}</Button>}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
