import type { ComponentProps, ReactNode, Ref } from "react"
import { cn } from "@/lib/utils"

/** 発話の行。最新ターンの起点はサーフェスの着地点になるので ref を受ける（#1416）。 */
export function UserTurnRow({ anchorRef, className, ...props }: ComponentProps<"div"> & { anchorRef?: Ref<HTMLDivElement> }) {
  return <div ref={anchorRef} className={cn("fade-in slide-in-from-bottom-1 animate-in flex justify-end duration-150", className)} {...props} />
}

/** 利用者の発話の吹き出し。`above` は吹き出しの上（添付チップなど）。 */
export function UserBubble({ children, above }: { children: ReactNode; above?: ReactNode }) {
  return (
    <div className="flex max-w-[85%] flex-col items-end gap-1.5">
      {above}
      <div className="wrap-break-word max-w-full rounded-lg bg-muted px-4 py-2.5 text-sm text-foreground whitespace-pre-wrap">{children}</div>
    </div>
  )
}

/** AI の応答の枠。中身（ブロックの並べ方・状態行）は画面が決める。 */
export function ReplyFrame({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("fade-in slide-in-from-bottom-1 animate-in px-2 text-foreground duration-150", className)} {...props} />
}
