import { ScrollViewport } from "@/components/ui/pane"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { FolderInput, FolderPlus } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { CreateProjectDialog } from "@/components/create-project-dialog"
import { ImportProjectDialog } from "@/components/import-project-dialog"
import { useProjects } from "@/hooks/useProjects"

// 管理対象プロジェクトが 0 件のときに表示する起点画面（#1215）。旧 SelectOrgRootPage の
// 「オーガニゼーションルートを選ぶ」強制フォルダ選択を廃止し、「既存プロジェクトをインポート」
// 「新しいプロジェクトを作成」の 2 アクションを提示する。どちらかを行うとレジストリに登録され、
// projects が非空になって通常画面へ遷移する。操作主体 = OS ユーザのため認証は行わない（#950）。
export default function WelcomePage() {
  useUiTranslation()
  const { isLoading, error } = useProjects()

  return (
    // Short content is centered; long content grows downwards inside the bounded viewport.
    <ScrollViewport className="bg-background p-6"><div className="flex min-h-full items-center justify-center">
      <Card className="w-full max-w-md">
        <CardHeader className="text-center">
          <div className="flex justify-center mb-4">
            <img
              src="/avatars/doggies_logo.png"
              alt="doggies"
              className="h-12 w-12 rounded-lg object-contain"
            />
          </div>
          <CardTitle className="text-2xl">{uiT("doggies へようこそ")}</CardTitle>
          <CardDescription>{uiT("プロジェクトを追加して始めましょう")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground text-center mb-2">
            {uiT("既存のプロジェクトフォルダをインポートするか、新しいプロジェクトを作成すると、doggies がそのプロジェクトを管理します。追加を繰り返して複数プロジェクトを扱えます。")}</p>

          {error && <p className="text-sm text-destructive text-center">{error}</p>}

          <ImportProjectDialog>
            <Button disabled={isLoading} className="w-full">
              <FolderInput className="mr-2 h-4 w-4" />
              {uiT("既存プロジェクトをインポート")}</Button>
          </ImportProjectDialog>

          <CreateProjectDialog>
            <Button variant="outline" disabled={isLoading} className="w-full">
              <FolderPlus className="mr-2 h-4 w-4" />
              {uiT("新しいプロジェクトを作成")}</Button>
          </CreateProjectDialog>
        </CardContent>
      </Card>
    </div></ScrollViewport>
  )
}
