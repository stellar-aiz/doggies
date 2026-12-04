import type { ReactNode } from "react"
import { Check, ChevronRight } from "lucide-react"
import { cn } from "@/lib/utils"

const TONE = {
  muted: "text-xs text-muted-foreground",
  error: "text-sm text-destructive",
  success: "flex items-center gap-1.5 text-xs font-medium text-emerald-600 dark:text-emerald-500",
  // 警告は Notice と同じくテーマの赤字だけで出し、アイコンを付けない（#3642）
  caution: "text-xs font-medium text-destructive",
} as const

type Tone = keyof typeof TONE

/** 会話の状態行（停止・準備中・エラー・変更通知）。文言は画面が翻訳して渡し、置き場所（余白）も画面が決める。 */
export function StatusNote({ tone, role, className, children }: { tone: Tone; role?: "status" | "alert"; className?: string; children: ReactNode }) {
  return (
    <p role={role ?? (tone === "error" ? "alert" : undefined)} className={cn(TONE[tone], className)}>
      {tone === "success" && <Check className="size-3.5 shrink-0" />}
      {children}
    </p>
  )
}

// 予告の文は CLI と同じ文字列で届き、強調（`**…**`）と等幅（`` `…` ``）の記号を含む（#3105）。
// 等幅を先に取り、強調の中の等幅は入れ子で描く。対にならない記号は文字のまま残す。
const INLINE_MARK = /`([^`]+)`|\*\*((?:`[^`]+`|[^`])+?)\*\*/g

function renderInlineMarks(text: string): ReactNode[] {
  const nodes: ReactNode[] = []
  let last = 0
  for (const match of text.matchAll(INLINE_MARK)) {
    if (match.index > last) nodes.push(text.slice(last, match.index))
    nodes.push(match[1] !== undefined
      ? <code key={match.index} className="rounded bg-muted box-decoration-clone px-1 py-0.5 font-mono">{match[1]}</code>
      : <strong key={match.index} className="font-semibold">{renderInlineMarks(match[2])}</strong>)
    last = match.index + match[0].length
  }
  if (last < text.length) nodes.push(text.slice(last))
  return nodes
}

/**
 * 起動前の予告（`preflight_warning`）。会話欄には見出し 1 行だけを出し、押されたら影響と対処を開く（#3097）。
 * 全文をそのまま出すと会話の書き出しを数百 px 押し下げるため。見出しを持たない予告（ファイル編集ターン・
 * 古い CLI）は影響文の先頭を 1 行に切って見出しの代わりにする。
 */
export function PreflightNote({ warning, className }: { warning: { title?: string; impact?: string; remedy?: string }; className?: string }) {
  return (
    <details className={cn("group/preflight", className)}>
      <summary className={cn(TONE.caution, "flex cursor-pointer items-center gap-1.5 list-none [&::-webkit-details-marker]:hidden")}>
        <span className="min-w-0 flex-1 truncate">{warning.title || warning.impact}</span>
        <ChevronRight className="size-3.5 shrink-0 transition-transform group-open/preflight:rotate-90" />
      </summary>
      <p className="pt-1 pb-1.5 text-xs leading-relaxed wrap-anywhere text-destructive">{renderInlineMarks(`${warning.impact ?? ""} ${warning.remedy ?? ""}`)}</p>
    </details>
  )
}

/**
 * ターンが書き換えたかの明示（#1382）。応答本文と並べて必ず出す。「更新しました」と書いてあるのに
 * ファイルは無傷、という状態を区別するため、変更なし・判定不能を目立たない表示に落とさない。
 * `changed` は 変更あり／変更なし／不明(null) の 3 値。
 */
export function ChangeNote({ changed, changedText, unchangedText, unknownText }: {
  changed: boolean | null
  changedText: string
  unchangedText: string
  unknownText: string
}) {
  if (changed === true) return <StatusNote tone="success" role="status">{changedText}</StatusNote>
  return <StatusNote tone="caution" role="status">{changed === false ? unchangedText : unknownText}</StatusNote>
}
