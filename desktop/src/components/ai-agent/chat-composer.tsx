import { useRef, useSyncExternalStore, type ClipboardEvent, type ReactNode } from "react"
import { ArrowUp, Square } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { cn } from "@/lib/utils"
import type { ComposerDraft } from "./composer-draft"

/**
 * Safari/WKWebView は変換確定の Enter で isComposing が既に false になっているため
 * (Chrome/Firefox は true のまま)、compositionend 直後の Enter も変換確定とみなして無視する。
 * この判定の持ち主はこのファイルだけ（#2771）。
 */
const IME_ENTER_GUARD_MS = 50

const TEXTAREA_SIZE = {
  default: "min-h-14 max-h-32 px-4 pt-2 pb-3",
  compact: "min-h-10 max-h-24 px-4 pt-1 pb-2",
} as const

export interface ChatComposerProps {
  value: string
  onValueChange: (value: string) => void
  /** Enter または送信ボタン。送信可否の判定は呼び出し側が持つ。 */
  onSubmit: () => void
  placeholder: string
  /** 実行中は送信ボタンが停止ボタンに替わる。 */
  busy?: boolean
  onStop?: () => void
  stopDisabled?: boolean
  sendDisabled?: boolean
  disabled?: boolean
  maxLength?: number
  rows?: number
  size?: keyof typeof TEXTAREA_SIZE
  textareaLabel?: string
  sendLabel?: string
  stopLabel?: string
  onFocus?: () => void
  onPaste?: (event: ClipboardEvent<HTMLTextAreaElement>) => void
  /** 枠の上（添付チップなど）。 */
  header?: ReactNode
  /** 送信ボタンの左（添付ボタンなど）。 */
  leading?: ReactNode
  /** 送信ボタンのすぐ左（文脈の消費など）。 */
  trailing?: ReactNode
}

/** 会話の入力欄。外観と Enter・IME の扱いだけを持ち、送信可否と実行ロジックは画面が持つ。 */
export function ChatComposer({
  value, onValueChange, onSubmit, placeholder,
  busy = false, onStop, stopDisabled, sendDisabled, disabled, maxLength, rows = 1,
  size = "default", textareaLabel, sendLabel, stopLabel, onFocus, onPaste, header, leading, trailing,
}: ChatComposerProps) {
  const composingEndedAtRef = useRef(0)
  return (
    <div className="flex w-full flex-col rounded-lg border border-border bg-background px-1 pt-2 transition-shadow has-[textarea:focus-visible]:ring-2 has-[textarea:focus-visible]:ring-ring/20">
      {header}
      <Textarea
        value={value}
        onChange={(e) => onValueChange(e.target.value)}
        onFocus={onFocus}
        onPaste={onPaste}
        onKeyDown={(e) => {
          if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return
          e.preventDefault()
          if (Date.now() - composingEndedAtRef.current < IME_ENTER_GUARD_MS) return
          onSubmit()
        }}
        onCompositionEnd={() => { composingEndedAtRef.current = Date.now() }}
        aria-label={textareaLabel}
        placeholder={placeholder}
        maxLength={maxLength}
        disabled={disabled}
        rows={rows}
        className={cn("mb-1 resize-none border-0 bg-transparent text-sm shadow-none outline-none focus-visible:ring-0 dark:bg-transparent", TEXTAREA_SIZE[size])}
      />
      <div className={cn("relative mx-2 mb-2 flex items-center gap-2", leading ? "justify-between" : "justify-end")}>
        {leading}
        <div className="flex items-center gap-3">
          {trailing}
          {busy ? (
            <Button size="icon-sm" onClick={onStop} disabled={stopDisabled} aria-label={stopLabel ?? uiT("生成を停止")}>
              <Square className="size-3 fill-current" />
            </Button>
          ) : (
            <Button size="icon-sm" onClick={onSubmit} disabled={sendDisabled} aria-label={sendLabel ?? uiT("送信")}>
              <ArrowUp className="size-4" />
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}

export interface DraftChatComposerProps extends Omit<ChatComposerProps, "value" | "onValueChange" | "onSubmit"> {
  draft: ComposerDraft
  /** 送信時に入力中の文字列を渡す。 */
  onSubmit: (text: string) => void
  /** 文字が空でも送れる（添付だけの送信）。 */
  sendableWithoutText?: boolean
}

/** 下書きを購読する入力欄。打鍵で再描画されるのはこのコンポーネントだけになる。 */
// stellar:debt(scope) 長い履歴を持つ作業支援AIだけが使い、他の会話画面は ChatComposer の制御入力のまま。upgrade: 他画面も下書きへ移し、入力欄を 1 つの形に揃える
export function DraftChatComposer({ draft, onSubmit, sendableWithoutText = false, sendDisabled, ...rest }: DraftChatComposerProps) {
  const value = useSyncExternalStore(draft.subscribe, draft.get)
  return (
    <ChatComposer
      {...rest}
      value={value}
      onValueChange={draft.set}
      onSubmit={() => onSubmit(draft.get())}
      sendDisabled={sendDisabled || (!value.trim() && !sendableWithoutText)}
    />
  )
}
