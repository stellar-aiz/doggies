import { useEffect, useState } from "react"
import { BookOpen, Trash2 } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useProjectMemory } from "@/hooks/use-project-memory"
import { listProjectMemories, ProjectMemoryError, type ProjectMemoryEntry } from "@/lib/project-memory"
import { REPO_ROOT } from "@/lib/repoRoot"
import { Button } from "@/components/ui/button"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { Notice } from "@/components/ai-agent/notice"
import { SkillLaunchButton } from "@/components/ai-agent/skill-launch-button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog"

// ドーベルマンのタブで共有メモリを確かめて直す入口（#3079）。AI の前提と利用者の認識が
// 食い違ったときのためのもので、Charter / Stakeholders より目立たせない: 件数が多いのでホームには
// 並べず、ボタンで開く別の面に一覧を出す（Issue #329）。ファイル名・保存先は見せず、説明と更新日時だけを
// 並べる（#2537 の「内部管理を意識させない」）。新規作成は会話で頼む。

type Listing = { status: "loading" } | { status: "ready"; entries: ProjectMemoryEntry[] } | { status: "error"; reason: string }

const updatedDate = (at: string) => new Date(at).toLocaleString("ja-JP")

function MemoryDialog({ projectDir, entry, onClose }: { projectDir: string; entry: ProjectMemoryEntry; onClose: () => void }) {
  useUiTranslation()
  const memory = useProjectMemory(projectDir, entry.path)
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const remove = async () => {
    if (!memory.remove) return
    setDeleting(true)
    setDeleteError(null)
    try {
      await memory.remove()
      onClose()
    } catch (error) {
      setDeleteError(error instanceof Error ? error.message : String(error))
      setDeleting(false)
    }
  }
  const dirty = memory.draft !== null && memory.draft !== memory.text
  // The confirmation lives inside the dialog's React tree. As a sibling, closing it was
  // treated as an outside interaction and closed the memory dialog too.
  return (
    <MarkdownPreviewDialog relPath={`memory:${entry.path}`} title={entry.description || uiT("（説明なし）")} file={memory}
      loadErrorMessage={uiT("記憶を読み込めませんでした（{{reason}}）", { reason: memory.readError ?? "transport_error" })}
      missingMessage={uiT("この記憶は見つかりません。閉じて一覧を更新してください。")}
      open onOpenChange={(open) => { if (!open) onClose() }} source="doberman-memory"
      footer={memory.remove && <div className="flex items-center justify-between gap-3">
        <span className="text-xs text-destructive" role={deleteError ? "alert" : undefined}>{deleteError}</span>
        <Button variant="ghost" size="sm" className="text-destructive" disabled={deleting || dirty || memory.saveState.status === "saving"}
          title={dirty ? uiT("未保存の編集があるため削除できません") : undefined} onClick={() => setConfirming(true)}>
          <Trash2 />{uiT("この記憶を削除")}
        </Button>
        <AlertDialog open={confirming} onOpenChange={setConfirming}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{uiT("この記憶を削除しますか？")}</AlertDialogTitle>
              <AlertDialogDescription>{uiT("削除した記憶は元に戻せません。")}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>{uiT("キャンセル")}</AlertDialogCancel>
              <AlertDialogAction onClick={() => void remove()}>{uiT("削除する")}</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </div>} />
  )
}

/**
 * 記憶の入口。一覧は開いている間だけマウントするので、読み込みはボタンを押したときに始まる（Issue #329）。
 * `reloadKey` が変わると一覧を読み直す（犬のターンが記憶を書き換えたかもしれない）。
 */
export function ProjectMemorySection({ projectDir, reloadKey }: { projectDir: string; reloadKey?: unknown }) {
  useUiTranslation()
  const [open, setOpen] = useState(false)
  const hint = uiT("AI がこのプロジェクトについて覚えていることです。認識が違うときは開いて直せます。")
  return <>
    <SkillLaunchButton icon={BookOpen} className="min-h-9 gap-0 px-0 py-1" title={uiT("記憶")} hint={hint} onClick={() => setOpen(true)} />
    {open && <Dialog open onOpenChange={setOpen}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>{uiT("記憶")}</DialogTitle>
          <DialogDescription>{hint}</DialogDescription>
        </DialogHeader>
        <MemoryList projectDir={projectDir} reloadKey={reloadKey} />
      </DialogContent>
    </Dialog>}
  </>
}

function MemoryList({ projectDir, reloadKey }: { projectDir: string; reloadKey?: unknown }) {
  const [listing, setListing] = useState<Listing>({ status: "loading" })
  const [opened, setOpened] = useState<ProjectMemoryEntry | null>(null)
  const [reloads, setReloads] = useState(0)

  useEffect(() => {
    let cancelled = false
    listProjectMemories(REPO_ROOT, projectDir)
      .then((entries) => { if (!cancelled) setListing({ status: "ready", entries }) })
      .catch((error: unknown) => {
        if (!cancelled) setListing({ status: "error", reason: error instanceof ProjectMemoryError ? error.reason : String(error) })
      })
    return () => { cancelled = true }
  }, [projectDir, reloadKey, reloads])

  if (listing.status === "loading") return <Notice role="status">{uiT("読み込み中…")}</Notice>
  if (listing.status === "error") {
    return listing.reason === "migration_required"
      ? <Notice role="status">{uiT("記憶の保存場所の移行が必要なため、記憶を表示できません。")}</Notice>
      : <Notice role="status">{uiT("記憶を読み込めませんでした（{{reason}}）", { reason: listing.reason })}</Notice>
  }
  if (!listing.entries.length) return <Notice role="status">{uiT("記憶はありません")}</Notice>
  return (
    <>
      <ul className="divide-y rounded-md border">
        {listing.entries.map((entry) => (
          <li key={entry.path}>
            <button type="button" className="flex w-full items-baseline gap-3 px-3 py-2 text-left text-sm hover:bg-muted/50" onClick={() => setOpened(entry)}>
              <span className="min-w-0 flex-1 truncate">{entry.description || uiT("（説明なし）")}</span>
              <span className="shrink-0 text-xs text-muted-foreground">{updatedDate(entry.updatedAt)}</span>
            </button>
          </li>
        ))}
      </ul>
      {opened && <MemoryDialog projectDir={projectDir} entry={opened} onClose={() => { setOpened(null); setReloads((n) => n + 1) }} />}
    </>
  )
}
