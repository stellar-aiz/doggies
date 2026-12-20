import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useRef, useState } from "react"
import { GitBranch } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import type { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import type { ContextMenuItem } from "@/components/ui/context-menu"
import type { ChatBackend } from "@/lib/chat-fork"

// 「この会話から新しく始める」（Issue #383）。両犬の会話で、メニュー・入力欄の代わりの案内・確認ダイアログを共有する。
// 続けてよいかの判定は Python（会話の一覧の fork_reason）が持ち、ここは理由の名前を文に直して示すだけ。

const FORK_LABEL = "この会話から新しく始める"
const backendLabel = (backend: ChatBackend) => backend === "claude" ? "Claude" : "Codex"

/** 会話一覧の行メニュー（… と右クリック）の項目。 */
export function ChatForkAction({ Item, disabledReason, onSelect }: {
  Item: typeof DropdownMenuItem | typeof ContextMenuItem
  disabledReason: string | null
  onSelect: () => void
}) {
  useUiTranslation()
  return (
    <>
      <Item disabled={disabledReason !== null} onSelect={onSelect}><GitBranch />{uiT(FORK_LABEL)}</Item>
      {disabledReason && <p className="max-w-64 px-2 py-1.5 text-xs text-muted-foreground">{uiT(disabledReason)}</p>}
    </>
  )
}

const REASONS: Record<string, string> = {
  other_client: "この会話は別の端末または別の OS ユーザーが作ったため、ここからは続けられません。",
  origin_absent: "この会話には作成元の記録が無いため（以前の版で作られた会話など）、ここからは続けられません。",
  client_unavailable: "この端末の ID を用意できないため、この会話はここからは続けられません。",
  other_provider: "この会話は別の接続先で作られたため、このままでは続けられません。",
}

/** 元のまま続けられない会話で、入力欄の代わりに出す。過去の発言は上に表示したまま読める。 */
export function ChatForkNotice({ reason, backend, disabled, onFork }: {
  reason: string; backend?: ChatBackend | null; disabled?: boolean; onFork: () => void
}) {
  useUiTranslation()
  return (
    <div role="status" className="mx-auto flex max-w-3xl flex-col gap-2 rounded-md border border-border bg-muted/40 px-4 py-3 text-sm">
      <p>{uiT(REASONS[reason] ?? "この会話は、ここからは続けられません。")}</p>
      <p className="text-xs text-muted-foreground">
        {uiT("過去の発言は読めます。続けるには、この会話から新しく始めてください。元の会話は変更されません。")}
        {backend && <> {uiT("元の接続先: {{backend}}", { backend: backendLabel(backend) })}</>}
      </p>
      <div><Button size="sm" disabled={disabled} onClick={onFork} className="gap-1.5"><GitBranch className="size-4" />{uiT(FORK_LABEL)}</Button></div>
    </div>
  )
}

/** 分岐の確認。接続先を選んで確定すると onConfirm を 1 回だけ呼ぶ。キャンセルでは何も作らない。 */
export function ChatForkDialog(props: {
  defaultBackend: ChatBackend; onClose: () => void; onConfirm: (backend: ChatBackend) => Promise<void>
}) {
  useUiTranslation()
  const [backend, setBackend] = useState<ChatBackend>(props.defaultBackend)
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
      await props.onConfirm(backend)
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
      <div className="flex items-center gap-3 text-sm">
        <span aria-hidden="true">{uiT("接続先")}</span>
        <Select value={backend} onValueChange={(value) => setBackend(value as ChatBackend)} disabled={pending}>
          <SelectTrigger className="w-40" aria-label={uiT("接続先")}><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="claude">{backendLabel("claude")}</SelectItem>
            <SelectItem value="codex">{backendLabel("codex")}</SelectItem>
          </SelectContent>
        </Select>
      </div>
      {error && <p role="alert">{uiT("新しい会話を作れませんでした。元の会話は変わっていません。もう一度お試しください。")}</p>}
      <DialogFooter>
        <Button variant="outline" disabled={pending} onClick={() => props.onClose()}>{uiT("キャンセル")}</Button>
        <Button disabled={pending} onClick={() => void confirm()}>{pending ? uiT("作成中…") : uiT("新しく始める")}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
