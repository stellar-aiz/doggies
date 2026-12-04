import type { ReactNode } from "react"
import { Loader2 } from "lucide-react"

const FRAME = "rounded-2xl border border-border px-4 py-3 text-sm text-muted-foreground"

/** 文書ビューアの「読み込み中」の枠（#2783）。文言は画面が翻訳して渡す。 */
export function LoadingNote({ children }: { children: ReactNode }) {
  return (
    <div className={`flex items-center gap-2 ${FRAME}`}>
      <Loader2 className="size-4 shrink-0 animate-spin" />
      {children}
    </div>
  )
}

/** 文書ビューアの「未生成・見つからない・読めない」の枠（#2783）。文言は画面が翻訳して渡す。 */
export function EmptyNote({ children }: { children: ReactNode }) {
  return <div className={FRAME}>{children}</div>
}
