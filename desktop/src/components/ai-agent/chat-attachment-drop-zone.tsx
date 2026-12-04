import { useEffect, useRef, useState, type ReactNode } from "react"
import { translate as uiT } from "@/lib/i18n"
import { clipboardFiles } from "@/lib/chat-attachments"
import { isFileDrag } from "@/lib/file-drop"
import type { AttachmentControls } from "./chat-attachment-controls"

/** 添付の保存・下書き管理は既存 controls が所有し、ここはドロップ操作だけを扱う。 */
export function ChatAttachmentDropZone({ controls, children }: {
  controls?: AttachmentControls | null
  children: ReactNode
}) {
  const [active, setActive] = useState(false)
  const depth = useRef(0)
  const enabled = !!controls
  useEffect(() => {
    if (!enabled) return
    const reset = () => { depth.current = 0; setActive(false) }
    const leaveWindow = (event: DragEvent) => { if (!event.relatedTarget) reset() }
    window.addEventListener("drop", reset)
    window.addEventListener("dragend", reset)
    window.addEventListener("blur", reset)
    window.addEventListener("dragleave", leaveWindow)
    return () => {
      window.removeEventListener("drop", reset)
      window.removeEventListener("dragend", reset)
      window.removeEventListener("blur", reset)
      window.removeEventListener("dragleave", leaveWindow)
    }
  }, [enabled])
  if (!controls) return children
  return <div className={`relative grid gap-4 rounded-lg ${active ? "ring-2 ring-primary" : ""}`}
    data-attachment-drop-zone
    onDragEnter={(event) => {
      if (!isFileDrag(event.dataTransfer)) return
      event.preventDefault()
      depth.current += 1
      setActive(true)
    }}
    onDragOver={(event) => {
      if (!isFileDrag(event.dataTransfer)) return
      event.preventDefault()
      event.dataTransfer.dropEffect = "copy"
      setActive(true)
    }}
    onDragLeave={() => {
      depth.current = Math.max(0, depth.current - 1)
      if (depth.current === 0) setActive(false)
    }}
    onDrop={(event) => {
      if (!isFileDrag(event.dataTransfer)) return
      event.preventDefault()
      event.stopPropagation()
      depth.current = 0
      setActive(false)
      // ディレクトリを File として受け取る WebView でも再帰読み込みしない。
      const directory = Array.from(event.dataTransfer.items)
        .map((item) => item.webkitGetAsEntry?.()).find((entry) => entry?.isDirectory)
      const files = clipboardFiles(event.dataTransfer)
      if (directory || files.length === 0) {
        controls.reject(directory?.name || uiT("ドロップした項目"), `unsupported_file_type: ${directory
          ? uiT("フォルダは添付できません。通常のファイルをドロップしてください。")
          : uiT("ファイルを取得できませんでした。通常のファイルをドロップしてください。")}`)
        return
      }
      controls.addFiles(files)
    }}>
    {children}
    {active && <div className="pointer-events-none absolute inset-0 flex items-center justify-center rounded-lg bg-background/90 text-sm font-medium" role="status">
      {uiT("ここにドロップしてファイルを添付")}
    </div>}
  </div>
}
