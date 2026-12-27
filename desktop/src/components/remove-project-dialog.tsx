import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useState } from "react"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { buttonVariants } from "@/components/ui/button"
import { useProjects } from "@/hooks/useProjects"
import type { ProjectEntry } from "@/lib/projects"

type RemoveProjectDialogProps = {
  project: ProjectEntry
  open: boolean
  onOpenChange: (open: boolean) => void
}

// レジストリ登録の解除（doggies project remove）の確認ダイアログ（#1446）。左ペインの行メニューと
// 失効プロジェクトの復旧カードの両方から使う共有部品。
//
// 制御コンポーネントにしているのは、呼び出し側の DropdownMenu が閉じるときに content ごと
// unmount されるため（Radix の仕様）。トリガーをメニュー内に置いたままにすると確認ダイアログも
// 一緒に消える。open は必ずメニューの外側の state で持つこと。
//
// removeProject の失敗は provider が throw する（共有 error には載せない。#1967）ので、
// 文言はここで受けてダイアログ内に出し、失敗時はダイアログを閉じない。
export function RemoveProjectDialog({ project, open, onOpenChange }: RemoveProjectDialogProps) {
  useUiTranslation()
  const { removeProject } = useProjects()
  const [error, setError] = useState<UiMessage | string | null>(null)

  const handleRemove = async () => {
    setError(null)
    try {
      await removeProject(project.path)
    } catch (e) {
      setError(errorUiMessage(e))
      return
    }
    onOpenChange(false)
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) setError(null)
        onOpenChange(next)
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{uiT("「{{name}}」を削除しますか？", { name: project.name })}</AlertDialogTitle>
          <AlertDialogDescription className="break-all">
            {uiT("登録とこの端末の実行ログを削除します。案件のフォルダやファイル自体は削除しません（{{path}}）。 もう一度使うときは設定画面からインポートし直せます。", { path: project.path })}</AlertDialogDescription>
        </AlertDialogHeader>
        {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}
        <AlertDialogFooter>
          <AlertDialogCancel>{uiT("キャンセル")}</AlertDialogCancel>
          {/* 失敗したらダイアログを開いたまま文言を出したいので、Radix の既定の
              「押したら閉じる」を止めて handleRemove の結果で閉じる。 */}
          <AlertDialogAction
            className={buttonVariants({ variant: "destructive" })}
            onClick={(e) => {
              e.preventDefault()
              void handleRemove()
            }}
          >
            {uiT("削除")}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
