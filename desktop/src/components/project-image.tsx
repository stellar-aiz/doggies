import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useState } from "react"
import { Loader2 } from "lucide-react"
import { Dialog, DialogContent } from "@/components/ui/dialog"
import { FilePreviewHeader } from "@/components/file-preview-frame"
import { FILE_PREVIEW_SIZE, focusDialogWindow } from "@/lib/file-preview"
import { useActiveProject } from "@/components/layout"
import { useProjectImage } from "@/hooks/use-project-image"
import { appendAppLog } from "@/lib/app-log"
import { cn } from "@/lib/utils"

// project 配下の画像の表示部品（#2962）。プレビュー（ツリー / 返答文のパスリンク）と
// チャットの画像記法が同じ読み取り口（useProjectImage → read_project_image）を通る。
//
// 開閉と失敗は applog に `[img-preview]` で残す（MarkdownPreviewDialog の `[md-preview]` と同じ流儀）。
// Rust 側の読み取り結果は `project_file action=read … entry=desktop_image` として別に残るので、
// ここでは「画面で何が見えたか」（開いた・閉じた・描けなかった）を書く。

function record(message: string): void {
  // 診断のための配管であって機能ではないので、書き込み失敗で表示を落とさない。
  try {
    void appendAppLog(message).catch((logError) => {
      console.error("[img-preview] failed to append app log", logError)
    })
  } catch (logError) {
    console.error("[img-preview] failed to append app log", logError)
  }
}

/** 画像 1 枚。読めない・描けないときは失敗表示に倒し、無反応にしない。 */
export function ProjectImageView({ projectDir, relPath, alt, className }: {
  projectDir: string | undefined
  relPath: string
  alt?: string
  className?: string
}) {
  useUiTranslation()
  const image = useProjectImage(projectDir, relPath)
  // 読めたがデコードできなかった（壊れたファイル・拡張子と中身の不一致）。
  const [decodeFailedUrl, setDecodeFailedUrl] = useState<string | null>(null)
  const failedKind = image.status === "error" ? image.kind
    : image.status === "ready" && decodeFailedUrl === image.url ? "decode" : null

  useEffect(() => {
    if (failedKind) record(`[img-preview] failed: ${relPath} kind=${failedKind}`)
  }, [failedKind, relPath])

  if (failedKind) return <span className="text-xs text-muted-foreground">{uiT("画像を読み込めませんでした。")}</span>
  if (image.status !== "ready") {
    return (
      <span className="flex items-center gap-2 text-xs text-muted-foreground">
        <Loader2 className="size-4 shrink-0 animate-spin" />
        {uiT("読み込んでいます…")}</span>
    )
  }
  return (
    <img
      src={image.url}
      alt={alt ?? relPath}
      onError={() => setDecodeFailedUrl(image.url)}
      className={cn("object-contain", className)}
    />
  )
}

export function ImagePreviewDialog({ projectDir, relPath, onOpenChange, actions }: {
  projectDir: string | undefined
  relPath: string
  onOpenChange: (open: boolean) => void
  /** 共通の画面のボタン（#3140）。ツリー・パスのリンクから開くときだけ渡す。チャットのサムネイルからは渡さない。 */
  actions?: { projectDir: string; relPath: string; from: string }
}) {
  useUiTranslation()
  // 表示専用で守る未保存状態が無いので、md-preview のような「アンマウントによる消滅」の記録は持たない。
  useEffect(() => record(`[img-preview] opened: ${relPath}`), [relPath])

  const handleOpenChange = (next: boolean) => {
    if (!next) record(`[img-preview] closed by user: ${relPath}`)
    onOpenChange(next)
  }

  return (
    <Dialog open onOpenChange={handleOpenChange}>
      <DialogContent showCloseButton={false} className={cn("flex max-h-[88vh] flex-col", FILE_PREVIEW_SIZE)}
        onOpenAutoFocus={focusDialogWindow}>
        <FilePreviewHeader heading={relPath} actions={actions} />
        <div className="flex min-h-0 min-w-0 flex-1 items-center justify-center overflow-auto">
          <ProjectImageView projectDir={projectDir} relPath={relPath} className="max-h-[75vh] max-w-full" />
        </div>
      </DialogContent>
    </Dialog>
  )
}

/** 返答文中の画像。押すとプレビューを開く。projectDir は開いているプロジェクトから取る。 */
export function ProjectImageThumbnail({ relPath, alt, className }: { relPath: string; alt?: string; className?: string }) {
  useUiTranslation()
  const projectDir = useActiveProject()?.path
  const [previewOpen, setPreviewOpen] = useState(false)
  return (
    <>
      <button type="button" title={uiT("画像を開く")} onClick={() => setPreviewOpen(true)}
        className={cn("my-1 block max-w-full rounded border border-border bg-muted/40 p-1", className)}>
        <ProjectImageView projectDir={projectDir} relPath={relPath} alt={alt} className="max-h-[60vh] max-w-full" />
      </button>
      {previewOpen && <ImagePreviewDialog projectDir={projectDir} relPath={relPath} onOpenChange={setPreviewOpen} />}
    </>
  )
}
