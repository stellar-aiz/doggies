import { useUiTranslation } from "@/hooks/useUiTranslation"
import { translate as uiT } from "@/lib/i18n"
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from '@/components/ui/dialog'

/**
 * 未承認の bind（#2442）を turn の前に 1 つずつ聞くダイアログ。
 *
 * 承認の実体（`doggies project bind approve` の spawn）は親が `onApprove` で持つ。ここは「このフォルダを、
 * 配下の秘密も含めて犬が読み書きできるようにする」ことを告げて、承認 / 今はしない を取るだけ。
 */
export function BindApproveDialog(props: {
  projectDir: string
  pending: string[]
  /** `pending` と同じ並びの正準パス（実際に開く場所）。 */
  pendingResolved: string[]
  onApprove: (path: string) => Promise<void>
  onClose: () => void
}) {
  useUiTranslation()
  const [index, setIndex] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const path = props.pending[index]
  if (!path) return null
  const next = () => {
    if (index + 1 < props.pending.length) setIndex(index + 1)
    else props.onClose()
  }
  const approve = async () => {
    setBusy(true)
    setError(null)
    try {
      await props.onApprove(path)
      next()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) props.onClose() }}>
    <DialogContent showCloseButton={false}
      onEscapeKeyDown={(e) => { if (busy) e.preventDefault() }}
      onInteractOutside={(e) => { if (busy) e.preventDefault() }}>
      <DialogTitle>{uiT("このフォルダを作業支援AIに開きますか？")}</DialogTitle>
      <DialogDescription>
        <code data-testid="bind-path">{path}</code>
        {props.pendingResolved[index] && props.pendingResolved[index] !== path && (
          <><br /><code data-testid="bind-resolved">{uiT("実際の場所: {{path}}", { path: props.pendingResolved[index] })}</code></>
        )}
        <br />
        {uiT("プロジェクト設定で提案されたフォルダです。承認すると、配下にある秘密のファイル（.env・鍵・token など）も含めて、作業支援AIがそのまま読み書きできるようになります。中身を信頼できるときだけ承認してください。")}
      </DialogDescription>
      {error && <p role="alert">{uiT("承認できませんでした: {{reason}}", { reason: error })}</p>}
      <DialogFooter>
        <Button variant="outline" disabled={busy} onClick={next}>{uiT("今はしない")}</Button>
        <Button disabled={busy} onClick={() => void approve()}>{busy ? uiT("承認中…") : uiT("承認する")}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
