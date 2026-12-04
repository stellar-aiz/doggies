import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useState } from "react"
import { ExternalLink, Eye } from "lucide-react"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { FilePreviewDialog } from "@/components/file-preview-dialog"
import { openWithDefaultApp } from "@/lib/file-preview"
import { useActiveProject } from "@/components/layout"
import { readProjectFile, resolveWorkFile, tryWorkPlaces } from "@/lib/project-files"
import { fileKindOf } from "@/lib/project-paths"
import { showProjectEntry } from "@/lib/reveal"

// AI の返答文に書かれたプロジェクト相対パス 1 件のリンク（#1953）。
//
// 成果物カード（ターン前後の FS 差分から導出）を廃止した代わりの確認導線。カードと違って
// 「どのフォルダか」を推測せず、AI が返答文に書いたパスをそのまま開く。プレビューは、ツリーと同じ
// 種類ごとの動きの表（#3140、lib/project-paths.ts の FILE_KINDS）に従って共通の画面を開く。
// 表にない拡張子は本文を描けないので Finder へ倒す。
//
// 実在確認はクリック時に行う。描画時にディスクを叩くと、返答文中のパスの数だけ FS を走査する
// ことになり、廃止した差分方式と同じ「描画のために FS を見る」構造へ戻ってしまう。
//
// 先月以前の作業は Doberman が月・年のフォルダへ移す（#3308）。書かれた場所に無ければ、名前の日付から
// 決まる移った先を順に試す（`tryWorkPlaces`。探索はしない）。各候補の表示は Rust の show_project_entry が担当する。

export function ProjectPathLink({ path, label = path }: { path: string; label?: string }) {
  useUiTranslation()
  const projectDir = useActiveProject()?.path
  const [previewOpen, setPreviewOpen] = useState(false)
  const [missing, setMissing] = useState(false)
  const [openError, setOpenError] = useState<string | null>(null)
  // プレビューで開く実際の場所（移った先で見つかったときは、書かれた場所と違う）。
  const [resolved, setResolved] = useState(path)
  const kind = fileKindOf(path)

  // 「見つかりません」は 2 つの導線で同じ扱いにする: プロジェクト未選択・操作の失敗を
  // どちらも同じ 1 つの案内に畳み、例外を外へ出さない。
  const runOrMissing = async (action: (dir: string) => Promise<void>) => {
    if (!projectDir) return setMissing(true)
    try {
      await action(projectDir)
      setMissing(false)
    } catch {
      setMissing(true)
    }
  }

  // .md のプレビューは開く前に読めるか確かめる。.md 以外は読めなければ共通の画面の中で失敗表示に
  // 倒れるので開く前に読まない（20MB まで読む画像・PDF を 2 回読まない）。表にない拡張子は本文を
  // 描けないので Finder 表示に倒す。MarkdownPreviewDialog も useProjectFile で
  // 同じファイルを読むので 1 クリックにつき読み取りが 2 回走るが、これは意図した取引である:
  // 「開いても失敗表示しか出ないダイアログ」を出さないため。ユーザーのクリック 1 回あたりの
  // 追加コストなので、描画ごとに走る類の無駄ではない。
  const preview = async () => {
    if (!kind) return reveal()
    if (!projectDir) return setMissing(true)
    if (kind.onClick === "open") {
      setOpenError(null)
      const file = await resolveWorkFile(projectDir, path)
      return setOpenError(await openWithDefaultApp(projectDir, file, "path-link"))
    }
    if (kind.view !== "markdown") {
      setResolved(await resolveWorkFile(projectDir, path))
      return setPreviewOpen(true)
    }
    return runOrMissing(async (dir) => {
      const found = await tryWorkPlaces(path, (candidate) => readProjectFile(dir, candidate))
      setResolved(found.path)
      setPreviewOpen(true)
    })
  }

  // 区切り文字はネイティブ側に委ねる（frontend で決め打つと Windows で壊れる）。
  const reveal = () => runOrMissing(async (dir) => {
    await tryWorkPlaces(path, (candidate) => showProjectEntry(dir, candidate))
  })

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            title={label}
            className="rounded bg-muted px-1 py-0.5 text-xs font-medium text-primary underline underline-offset-2"
          >
            {label}
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <DropdownMenuItem onSelect={() => void preview()}>
            <Eye />
            {uiT("プレビュー")}</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => void reveal()}>
            <ExternalLink />
            {uiT("フォルダを開く")}</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {missing && <span className="ml-1 text-xs text-muted-foreground">{uiT("（見つかりません）")}</span>}
      {openError && <span role="alert" className="ml-1 text-xs text-destructive">{openError}</span>}
      {previewOpen && projectDir && (
        <FilePreviewDialog projectDir={projectDir} relPath={resolved} onOpenChange={setPreviewOpen} from="path-link" />
      )}
    </>
  )
}
