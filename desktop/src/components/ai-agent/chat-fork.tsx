import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useRef, useState } from "react"
import { GitBranch } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog"
import type { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import type { ContextMenuItem } from "@/components/ui/context-menu"

// 「この会話から新しく始める」（Issue #383。接続先に続きが無いときも、Issue #387）。両犬の会話で、メニュー・送れなかったときの案内・確認ダイアログを共有する。
// 続けてよいかは送ったときに Python が判定し、止めた理由の名前（forkReason）だけが届く。接続先は設定のもの。

const FORK_LABEL = "この会話から新しく始める"

/** 会話一覧の行メニュー（… と右クリック）の項目。 */
export function ChatForkAction({ Item, onSelect }: {
  Item: typeof DropdownMenuItem | typeof ContextMenuItem
  onSelect: () => void
}) {
  useUiTranslation()
  return <Item onSelect={onSelect}><GitBranch />{uiT(FORK_LABEL)}</Item>
}

/** 元の会話に送れなかったとき、入力欄の代わりに出す。過去の発言は上に表示したまま読める。 */
export function ChatForkNotice({ reason, onFork }: { reason: string; onFork: () => void }) {
  useUiTranslation()
  return (
    <div role="status" className="mx-auto flex max-w-3xl flex-col gap-2 rounded-md border border-border bg-muted/40 px-4 py-3 text-sm">
      <p>{uiT(reason === "other_provider"
        ? "この会話は、設定で選んでいる接続先とは別の接続先で作られたため、続けられません。"
        : reason === "resume_state_missing"
          ? "この会話の続きが接続先に見つからなかったため、続けられません。"
          : "この会話は別の端末・別の OS ユーザーで作られたか、作成元の記録が無いため、ここからは続けられません。")}</p>
      <p className="text-xs text-muted-foreground">{uiT("続けるには、この会話から新しく始めてください。元の会話は変更されません。")}</p>
      <div><Button size="sm" onClick={onFork} className="gap-1.5"><GitBranch className="size-4" />{uiT(FORK_LABEL)}</Button></div>
    </div>
  )
}

/** 分岐の確認。確定すると onConfirm を 1 回だけ呼ぶ。キャンセルでは何も作らない。 */
export function ChatForkDialog(props: { onClose: () => void; onConfirm: () => Promise<void> }) {
  useUiTranslation()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState(false)
  const guard = useRef(false)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const confirm = async () => {
    if (guard.current) return
    guard.current = true
    setPending(true)
    setError(false)
    try {
      await props.onConfirm()
      if (mounted.current) props.onClose()
    } catch {
      if (mounted.current) setError(true)
    } finally {
      guard.current = false
      if (mounted.current) setPending(false)
    }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !guard.current) props.onClose() }}>
    <DialogContent showCloseButton={false}
      onEscapeKeyDown={(e) => { if (guard.current) e.preventDefault() }}
      onInteractOutside={(e) => { if (guard.current) e.preventDefault() }}>
      <DialogTitle>{uiT(FORK_LABEL)}</DialogTitle>
      <DialogDescription>{uiT("これまでの発言を引き継ぎます。元の会話は変更されません。")}</DialogDescription>
      {error && <p role="alert">{uiT("新しい会話を作れませんでした。元の会話は変わっていません。もう一度お試しください。")}</p>}
      <DialogFooter>
        <Button variant="outline" disabled={pending} onClick={() => props.onClose()}>{uiT("キャンセル")}</Button>
        <Button disabled={pending} onClick={() => void confirm()}>{pending ? uiT("作成中…") : uiT("新しく始める")}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
