import { MarkdownDoc } from "@/components/ai-agent/markdown-doc"
import { useState } from "react"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"

// project 配下の .md カード。ファイル名を並べ、本文の読み書きは共通ダイアログが所有する。
export function ProjectFileDoc({
  projectDir,
  relPath,
  filename,
  caption,
  reloadKey,
  missingAsEmpty = false,
  onSaved,
}: {
  projectDir: string | undefined
  relPath: string | undefined
  filename: string
  /** カードの名前の下に添える 1 行（呼び名で並べるときのファイル名）。 */
  caption?: string
  /** 「外から書き換わったかもしれない」の合図。値が変わると読み直す（useProjectFile の契約）。 */
  reloadKey?: unknown
  /**
   * 読み取り失敗を「未作成」とみなし、空のカードを出して保存で作成させる（#1947 の文脈ファイル）。
   * 既定は false（成果物のように「無いなら無い」と伝えたい呼び出し側の挙動）。
   */
  missingAsEmpty?: boolean
  /** 保存が完了するたびに呼ぶ（#3677）。 */
  onSaved?: () => void
}) {
  const [open, setOpen] = useState(false)
  if (!projectDir || !relPath) return null
  return (
    <>
      <MarkdownDoc filename={filename} caption={caption} value="" onOpen={() => setOpen(true)} />
      {open && (
        <MarkdownPreviewDialog projectDir={projectDir} relPath={relPath} open onOpenChange={setOpen}
          reloadKey={reloadKey} missingAsEmpty={missingAsEmpty} source="document-card" onSaved={onSaved} />
      )}
    </>
  )
}

export function ReadOnlyMarkdownCard({ filename, content }: { filename: string; content: string }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <MarkdownDoc filename={filename} value="" onOpen={() => setOpen(true)} />
      {open && <MarkdownPreviewDialog relPath={filename} content={content} open onOpenChange={setOpen} readOnly source="document-card" />}
    </>
  )
}
