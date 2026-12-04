import type { ReactNode } from "react"

/**
 * 警告・エラーの本文（#2783・#3642）。背景・枠・アイコンを付けず、テーマの赤字だけで出す。
 * 箇条書きなどの塊を渡せるよう `<div>` で包む。文言は画面が翻訳して渡し、`role` と置き場所も画面が決める。
 */
export function Notice({ role, children }: { role?: "status" | "alert"; children: ReactNode }) {
  return <div role={role} className="text-sm text-destructive">{children}</div>
}
