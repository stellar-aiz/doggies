import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useState } from "react"
import { AlertTriangle, FolderSearch, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { RemoveProjectDialog } from "@/components/remove-project-dialog"
import { chooseDirectory } from "@/lib/dialog"
import { useProjects } from "@/hooks/useProjects"
import type { ProjectEntry } from "@/lib/projects"

type ProjectMissingNoticeProps = {
  project: ProjectEntry
  /** relink 成功時に、選び直した新しいパスを親（Layout の選択状態）へ通知する。 */
  onRelinked: (newPath: string) => void
}

// レジストリの path がディスクに無い（フォルダのリネーム / 移動で stale になった）プロジェクトを
// 選択したときに、中央ペイン全体を置き換えて出す復旧案内（#1315）。silent empty（履歴なしに
// 見える誤解）を避け、フォルダを選び直す relink 動線を提供する。セッション・ログの実データは
// {project}/.doggies/ ごと新フォルダへ移動しているため、relink だけで閲覧が全て復活する。
export function ProjectMissingNotice({ project, onRelinked }: ProjectMissingNoticeProps) {
  useUiTranslation()
  const { relinkProject, isLoading } = useProjects()
  const [picking, setPicking] = useState(false)
  const [error, setError] = useState<UiMessage | string | null>(null)
  // 「もう使わないフォルダ」の出口（#1446）。relink（復旧）だけだと選び直す先が無いケースで
  // この画面が行き止まりになる。
  const [confirmRemove, setConfirmRemove] = useState(false)

  // フォルダ選択 → relink。キャンセルは何もしない。relink の失敗は provider が throw する
  // （共有 error には載せない。#1967）ので、ここで受けてこのカードに出す。
  const pickAndRelink = async () => {
    setPicking(true)
    setError(null)
    let dir: string | null = null
    try {
      dir = await chooseDirectory()
    } catch {
      // ダイアログ起動自体の失敗はキャンセル同様に扱う（再クリックで再試行できる。#952）
    }
    try {
      if (!dir) return
      await relinkProject(project.path, dir)
      onRelinked(dir)
    } catch (e) {
      setError(errorUiMessage(e))
    } finally {
      setPicking(false)
    }
  }

  return (
    <div className="flex flex-1 items-center justify-center bg-background p-6">
      <Card className="w-full max-w-lg">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <AlertTriangle className="h-5 w-5 shrink-0 text-amber-500" />
            {uiT("プロジェクトのフォルダが見つかりません")}</CardTitle>
          <CardDescription className="break-all">{uiT("登録されているパス:") + " "}{project.path}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">
            {uiT("フォルダの名前を変更・移動しましたか？新しい場所を選び直すと登録が付け替わり、 過去のセッションやログもそのまま見られるようになります（お気に入り・組織の設定も 引き継がれます）。")}</p>

          {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}

          <Button className="w-full" disabled={picking || isLoading} onClick={() => void pickAndRelink()}>
            <FolderSearch className="mr-2 h-4 w-4" />
            {uiT("フォルダを選び直す")}</Button>

          <Button
            variant="ghost"
            className="w-full text-muted-foreground"
            disabled={picking || isLoading}
            onClick={() => setConfirmRemove(true)}
          >
            <Trash2 className="mr-2 h-4 w-4" />
            {uiT("登録を削除する")}</Button>
          <RemoveProjectDialog project={project} open={confirmRemove} onOpenChange={setConfirmRemove} />
        </CardContent>
      </Card>
    </div>
  )
}
