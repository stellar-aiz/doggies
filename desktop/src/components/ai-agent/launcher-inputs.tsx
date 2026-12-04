import { ChatAttachmentDropZone } from "./chat-attachment-drop-zone"
import { useEffect } from "react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useSelectedPaths } from "@/components/layout"
import { LauncherQuestion, LauncherTextarea } from "@/components/ai-agent/launcher-question"
import { useLauncherFocus } from "@/components/ai-agent/launcher-focus"
import { SelectedPathChips } from "@/components/ai-agent/selected-path-chips"
import { ChatAttachmentChips, ChatAttachmentPicker, pasteAttachments } from "@/components/ai-agent/chat-attachment-controls"
import { useLauncherAttachments } from "@/components/ai-agent/launcher-attachments"

/** Both launcher types accept the same optional request and project tree attachments. */
export function LauncherInputs({ request, onRequestChange, question, placeholder, localizeCopy = false, initialFocus = true, requestMark = "optional" }: {
  request: string
  onRequestChange: (value: string) => void
  question?: string
  placeholder?: string
  localizeCopy?: boolean
  initialFocus?: boolean
  requestMark?: "optional" | "required" | null
}) {
  useUiTranslation()
  const { paths, toggle, openTree } = useSelectedPaths()
  const focusRef = useLauncherFocus<HTMLTextAreaElement>(initialFocus)
  const attachments = useLauncherAttachments()
  useEffect(() => { openTree() }, [openTree])
  return <ChatAttachmentDropZone controls={attachments}>
    <LauncherQuestion label={question ? (localizeCopy ? uiT(question) : question) : uiT("スキルへの依頼内容を入力してください。")} mark={requestMark ?? undefined}>
      <LauncherTextarea ref={focusRef} value={request} onChange={(event) => onRequestChange(event.target.value)}
        onPaste={attachments ? (event) => pasteAttachments(event, attachments.addFiles) : undefined}
        placeholder={placeholder ? (localizeCopy ? uiT(placeholder) : placeholder) : uiT("依頼内容を入力してください（空欄でも開始できます）")} />
    </LauncherQuestion>
    <LauncherQuestion label={uiT("参考資料")} mark="optional">
      <p className="text-xs text-muted-foreground">
        {attachments
          ? uiT("ファイルはここへドロップ、入力欄へ貼り付け、または📎ボタンで追加できます。プロジェクト内の資料は右のツリーから選べます。")
          : uiT("資料があれば右のプロジェクトツリーでファイルやフォルダにマウスを乗せ、📎 ボタンで追加してください。選ばずに開始することもできます。")}
      </p>
      {paths.length > 0 && <SelectedPathChips paths={paths} onRemove={toggle} />}
      {attachments && <><ChatAttachmentChips controls={attachments} /><ChatAttachmentPicker controls={attachments} /></>}
    </LauncherQuestion>
  </ChatAttachmentDropZone>
}
