import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
// doggies CLI ターン失敗時のエラー表示（#1744）。
//
// メッセージ本文に加え、アプリログ（release ビルドでも `tauri_plugin_log`
// が書き込む OS 標準ログディレクトリ）と RunLog（端末内の案件別ログ）を
// それぞれ OS のファイルマネージャで開くボタンを出す。以前は `.doggies/logs/` の場所を
// 文章で案内するだけで、ユーザーが自力でパスを辿る必要があった。
//
// 本文は MarkdownText に流さず整形済みテキストとして描く。CLI 側のエラーは
// `startup_failure_message`（#1747）のように「見出し + 終了コード + stderr 末尾」を
// 単一改行で並べた複数行テキストで、MarkdownText（remarkGfm のみ・`remark-breaks` 無し）に
// 通すと CommonMark どおり段落内の改行が空白へ潰れ、真因が UI 上だけ消える。

import { FolderOpen } from "lucide-react"
import { Button } from "@/components/ui/button"
import { MarkdownText } from "@/components/markdown-text"
import { openInFileManager } from "@/lib/reveal"
import { getProjectLogDir } from "@/lib/projects"
import { REPO_ROOT } from "@/lib/repoRoot"
import { getAppLogDir } from "@/lib/app-log"

export function TurnErrorNotice({ text, projectDir, uiMessage }: { text: string; projectDir: string; uiMessage?: UiMessage }) {
  useUiTranslation()
  return (
    <div className="space-y-2">
      <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{uiMessage ? renderUiMessage(uiMessage) : text}</p>
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          variant="outline"
          className="h-8 gap-1.5"
          onClick={() => void getAppLogDir().then(openInFileManager)}
        >
          <FolderOpen className="size-3.5" />
          {uiT("アプリログを開く")}</Button>
        <Button
          size="sm"
          variant="outline"
          className="h-8 gap-1.5"
          onClick={() => void getProjectLogDir(REPO_ROOT, projectDir).then(openInFileManager)}
        >
          <FolderOpen className="size-3.5" />
          {uiT("RunLog を開く")}</Button>
      </div>
    </div>
  )
}

// 呼び出し元は「1 ターンの応答を表示する」箇所で isError の分岐だけが要る。同形の
// 三項分岐になるため、ここに集約する（各ファイルの Turn 型は微妙に異なるため text/isError/
// projectDir だけを取る最小の props にする）。
export function TurnReply({
  text,
  isError,
  uiMessage,
  projectDir,
}: {
  text: string
  isError?: boolean
  uiMessage?: UiMessage
  projectDir: string
}) {
  return isError ? <TurnErrorNotice text={text} uiMessage={uiMessage} projectDir={projectDir} /> : <MarkdownText>{text}</MarkdownText>
}
