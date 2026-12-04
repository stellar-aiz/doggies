import { ScrollViewport } from "@/components/ui/pane"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useState } from "react"
import { useChatSurface } from "@/hooks/use-chat-surface"
import { ChatComposer } from "@/components/ai-agent/chat-composer"
import { StatusNote } from "@/components/ai-agent/status-note"
import { useListenSession, type ListenSession } from "@/hooks/useListenSession"

/** private 会話は会議 state のみ。議事録メンテの編集チャットとは結合しない。 */
export function ShepherdLiveChat({ session }: { session: ListenSession }) {
  useUiTranslation()
  const { sendChat } = useListenSession()
  const [input, setInput] = useState("")
  const [error, setError] = useState<UiMessage | string | null>(null)
  const [sending, setSending] = useState(false)
  const { scrollRef, anchorRef, beginTurn } = useChatSurface({ anchor: "bottom" })
  useEffect(() => { beginTurn() }, [session.chatMessages, beginTurn])
  const disabled = !session.chatAvailable || session.stopRequested || session.processExited || session.phase !== "live" || session.chatPending || sending
  const submit = async () => {
    if (disabled || !input.trim() || !sendChat) return
    setSending(true)
    setError(null)
    try { await sendChat(session.id, input.trim()); setInput("") }
    catch (err) { setError(errorUiMessage(err)) }
    finally { setSending(false) }
  }
  return (
    <section aria-label={uiT("シェパードとの会議中チャット")} className="shrink-0 border-t border-border px-4 py-3">
      <p className="text-sm font-medium">{uiT("シェパードに話しかける")}</p>
      <p className="mb-2 text-xs text-muted-foreground">{uiT("この会話はあなた専用です。会議チャットや議事録には入りません。")}</p>
      <ScrollViewport ref={scrollRef} role="log" aria-label={uiT("会議中チャットの会話")} className="max-h-48 space-y-2 text-sm">
        {session.chatMessages?.map((message) => <p key={message.id} className="whitespace-pre-wrap"><span className="mr-2 font-medium">{message.role === "user" ? uiT("あなた") : uiT("シェパード")}</span>{message.text}</p>)}
        {(session.chatPending || sending) && <StatusNote tone="muted" role="status" className="text-sm">{uiT("回答を待っています…")}</StatusNote>}
        <div ref={anchorRef} />
      </ScrollViewport>
      {(error || session.chatError) && <StatusNote tone="error" className="my-2 text-xs">{renderUiMessage(error || session.chatError || "")}</StatusNote>}
      <div className="mt-2">
        <ChatComposer textareaLabel={uiT("シェパードへの質問")} placeholder={uiT("会議の内容について質問…")} value={input} onValueChange={setInput} maxLength={10000} disabled={disabled}
          sendLabel={uiT("質問を送信")} sendDisabled={disabled || !input.trim()} onSubmit={() => void submit()} />
      </div>
      {!session.chatAvailable && !session.chatError && <StatusNote tone="muted" className="mt-1">{uiT("会議チャットの開始を待っています…")}</StatusNote>}
    </section>
  )
}
