import { useRef, type ClipboardEvent } from "react"
import { Paperclip, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { translate as uiT } from "@/lib/i18n"
import { clipboardFiles, draftAttachmentName, type DraftAttachment } from "@/lib/chat-attachments"
import { basename } from "@/lib/utils"

const ACCEPT = ".png,.jpg,.jpeg,.pdf,.txt,.md,.csv,.xlsx,.docx,.pptx"
const NON_RETRYABLE = new Set(["unsupported_file_type", "attachment_size_out_of_range", "attachment_total_size_exceeded", "attachment_count_exceeded"])

export type AttachmentControls = {
  entries: DraftAttachment[]
  unready: boolean
  addFiles: (files: File[]) => void
  reject: (name: string, reason: string) => void
  retry: (entry: DraftAttachment) => void
  remove: (entry: DraftAttachment) => void
}

// eslint-disable-next-line react-refresh/only-export-components
export function pasteAttachments(event: ClipboardEvent<HTMLTextAreaElement>, addFiles: AttachmentControls["addFiles"]) {
  const files = clipboardFiles(event.clipboardData)
  if (files.length === 0) return
  // PowerPoint などは選択した文字に画像版を添えて渡す。文字があれば画像は描画の写しとみなし、標準の文字挿入に任せる。
  if (files.every(file => file.type.startsWith("image/")) && /\S/.test(event.clipboardData.getData("text/plain"))) return
  event.preventDefault()
  addFiles(files)
}

export function ChatAttachmentChips({ controls }: { controls: AttachmentControls }) {
  if (controls.entries.length === 0) return null
  return <>
    <div className="flex flex-wrap gap-1.5 px-3 pb-2" aria-label={uiT("貼り付けたファイル")}>
      {controls.entries.map((entry) => <span key={entry.id} title={entry.saved?.relPath ?? entry.error}
        className="inline-flex max-w-full items-center gap-1 rounded-full border border-border px-2.5 py-1 text-xs">
        <Paperclip className="size-3 shrink-0" />
        <span className="max-w-48 truncate">{entry.saved?.name ?? draftAttachmentName(entry)}</span>
        <span className="text-muted-foreground">{entry.status === "saved" ? uiT("プロジェクトに保存済み") : entry.status === "pending" ? uiT("保存中") : uiT("失敗: {{value0}}", { value0: entry.error })}</span>
        {entry.saved && <span className="max-w-60 truncate text-muted-foreground">{entry.saved.relPath}</span>}
        {entry.status === "error" && entry.file && !NON_RETRYABLE.has(entry.error ?? "")
          && <button type="button" onClick={() => controls.retry(entry)}>{uiT("再試行")}</button>}
        <button type="button" aria-label={uiT("{{value0}} を{{value1}}", { value0: draftAttachmentName(entry), value1: uiT("添付から外す") })}
          onClick={() => controls.remove(entry)}><X className="size-3" /></button>
      </span>)}
    </div>
    <p className="px-3 pb-1 text-xs text-muted-foreground">{uiT("添付を外しても保存済みの原本は残ります。")}</p>
  </>
}

/** 送信済みの発話の上に出す添付チップ。missing は記録上見つからなかったパス。 */
export function SentAttachmentChips({ paths, missing }: { paths: string[]; missing?: string[] }) {
  return (
    <div className="flex flex-col items-end gap-1">
      {paths.map((p) => (
        <span
          key={p}
          title={p}
          className="inline-flex max-w-full items-center gap-1 rounded-full bg-accent px-2.5 py-1 text-xs text-foreground"
        >
          <Paperclip className="size-3 shrink-0 text-muted-foreground" />
          <span className="truncate">{basename(p)}</span>
          {missing?.includes(p) && <span className="text-destructive">{uiT("見つかりません")}</span>}
        </span>
      ))}
    </div>
  )
}

export function ChatAttachmentPicker({ controls }: { controls: AttachmentControls }) {
  const ref = useRef<HTMLInputElement>(null)
  return <>
    <input ref={ref} type="file" multiple className="hidden" accept={ACCEPT}
      onChange={(event) => { controls.addFiles(Array.from(event.target.files ?? [])); event.target.value = "" }} />
    <Button size="icon-sm" variant="ghost" type="button" aria-label={uiT("ファイルを添付")}
      onClick={() => ref.current?.click()}><Paperclip className="size-4" /></Button>
  </>
}
