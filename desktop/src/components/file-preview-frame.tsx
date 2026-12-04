import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useState } from "react"
import { AppWindow, FolderOpen, XIcon } from "lucide-react"
import { DialogClose, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { openWithDefaultApp, recordFileAction } from "@/lib/file-preview"
import { joinPath } from "@/lib/path"
import { fileKindOf } from "@/lib/project-paths"
import { openInFileManager } from "@/lib/reveal"

// ファイルをクリックしたときの共通の画面（#3140）の外枠。.md・画像・テキスト・PDF・案内のどれを
// 中身に入れても、大きさと上部（見出し・「既定のアプリで開く」・「フォルダを開く」・閉じる）がそろう。
// 各ダイアログ（MarkdownPreviewDialog・ImagePreviewDialog・FilePreviewDialog）は、開閉の扱いが違うので
// Dialog 自体はそれぞれが持ち、この部品からは上部だけを使う（大きさは lib/file-preview.ts の FILE_PREVIEW_SIZE）。

/**
 * 共通の画面の上部。`actions` に project とファイルを渡すと、表に従って「既定のアプリで開く」と
 * 「フォルダを開く」を出す。渡さなければ見出しと閉じるだけ（チャットのサムネイルの画像プレビュー、
 * ディスクのファイルではない本文など）。
 */
export function FilePreviewHeader({ heading, actions }: {
  heading: string
  actions?: { projectDir: string; relPath: string; from: string }
}) {
  useUiTranslation()
  const [error, setError] = useState<string | null>(null)
  const kind = actions ? fileKindOf(actions.relPath) : null

  const openApp = async () => {
    if (!actions) return
    setError(null)
    setError(await openWithDefaultApp(actions.projectDir, actions.relPath, actions.from))
  }
  const revealFolder = async () => {
    if (!actions) return
    setError(null)
    try {
      // 区切り文字はネイティブ側に委ねる（frontend で決め打つと Windows で壊れる）。
      await openInFileManager(await joinPath(actions.projectDir, actions.relPath))
      recordFileAction(`[file-open] revealed: ${actions.relPath} (from: ${actions.from})`)
    } catch (e) {
      recordFileAction(`[file-open] reveal failed: ${actions.relPath} (from: ${actions.from}) error=${e instanceof Error ? e.message : String(e)}`)
      setError(uiT("フォルダを開けませんでした。"))
    }
  }

  return (
    <DialogHeader className="gap-2 text-left">
      <div className="flex flex-row items-start gap-4">
        <DialogTitle className="min-w-0 flex-1 text-base break-all">{heading}</DialogTitle>
        {actions && kind && (
          <div className="flex shrink-0 items-center gap-1">
            {kind.openWithApp && (
              <Button variant="outline" size="sm" onClick={() => void openApp()}>
                <AppWindow />
                {uiT("既定のアプリで開く")}</Button>
            )}
            <Button variant="outline" size="sm" onClick={() => void revealFolder()}>
              <FolderOpen />
              {uiT("フォルダを開く")}</Button>
          </div>
        )}
        <Button variant="ghost" size="icon-sm" asChild>
          <DialogClose aria-label="Close"><XIcon /></DialogClose>
        </Button>
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </DialogHeader>
  )
}
