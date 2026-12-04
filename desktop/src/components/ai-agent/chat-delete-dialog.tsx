import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from '@/components/ui/dialog'

export function ChatDeleteDialog(props: {
  targetId: string; targetTitle: string; onClose: () => void; onConfirm: () => Promise<void>
}) {
  useUiTranslation()
  const [target, setTarget] = useState(props)
  const [pending, setPending] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const invocation = useRef(0)
  const guard = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; invocation.current = invocation.current + 1 }
  }, [])
  if (!pending && (target.targetId !== props.targetId || target.targetTitle !== props.targetTitle)) {
    setTarget(props)
    setError(false)
    setBusy(false)
  }
  const confirm = async () => {
    if (guard.current) return
    guard.current = true
    const id = ++invocation.current
    const current = () => mounted.current && invocation.current === id
    setPending(true)
    setError(false)
    const timer = setTimeout(() => { if (current()) setBusy(true) }, 200)
    try {
      // Caller performs a synchronous latest-authority lookup at this boundary.
      await props.onConfirm()
      if (current()) target.onClose()
    } catch {
      if (current()) setError(true)
    } finally {
      clearTimeout(timer)
      if (current()) { guard.current = false; setPending(false); setBusy(false) }
    }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !guard.current) target.onClose() }}>
    <DialogContent showCloseButton={false}
      onEscapeKeyDown={(e) => { if (guard.current) e.preventDefault() }}
      onInteractOutside={(e) => { if (guard.current) e.preventDefault() }}>
      <DialogTitle>{uiT("「{{title}}」の履歴を削除しますか？", { title: target.targetTitle })}</DialogTitle>
      <DialogDescription>{uiT("会話の履歴のみが削除され、プロジェクト内のファイルは削除されません。")}</DialogDescription>
      {error && <p role="alert">{uiT("会話を削除できませんでした。もう一度お試しください。")}</p>}
      <DialogFooter>
        <Button variant="outline" disabled={pending} onClick={() => target.onClose()}>{uiT("キャンセル")}</Button>
        <Button variant="destructive" disabled={pending} onClick={() => void confirm()}>
          {busy ? uiT("削除中…") : uiT("削除")}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
