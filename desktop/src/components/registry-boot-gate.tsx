import { ScrollViewport } from "@/components/ui/pane"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { AlertTriangle, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useProjects } from "@/hooks/useProjects"

// 起動時にレジストリ（~/.doggies/config/projects.json）を読めているかだけを出す全画面ゲート
// （#1865）。取得中の空配列や取得失敗を WelcomePage へ畳まず、通常画面が一瞬表示される遷移も
// 避ける。
//
// このゲートは **App.tsx が initialLoaded === false のときにだけ**描く（#1967）。以前は
// AppRoutes が isLoading / error を直接見ていたため、レジストリを書き換える操作（新規作成 /
// インポート / 削除 / ★トグル / relink）のたびに AppShell ごと unmount され、実行中の
// ハスキーのターン・停止ハンドル・Agent 一覧への publish が失われていた。読み込み状態を見る
// コードをこのファイルへ隔離することで、AiAgentPanel を抱えるファイルからレジストリの
// 読み込み状態が構造的に見えなくなる（architecture-contract.test.ts の契約 7）。
export function RegistryBootGate() {
  useUiTranslation()
  const { isLoading, error, refresh } = useProjects()

  // 読み込み中を error より優先する（再試行中に古い失敗文言を出さない）。
  if (isLoading || !error) {
    return (
      <ScrollViewport><div
        role="status"
        aria-live="polite"
        className="flex min-h-full items-center justify-center bg-background p-6"
      >
        <div className="flex items-center gap-3 text-muted-foreground">
          <Loader2 className="size-5 animate-spin" />
          <p>{uiT("プロジェクトを読み込んでいます…")}</p>
        </div>
      </div></ScrollViewport>
    )
  }

  return (
    <ScrollViewport><div role="alert" className="flex min-h-full items-center justify-center bg-background p-6">
      <div className="flex w-full max-w-lg flex-col items-center gap-4 text-center">
        <AlertTriangle className="size-8 text-destructive" />
        <div className="space-y-2">
          <h1 className="text-xl font-semibold">{uiT("プロジェクトを読み込めませんでした")}</h1>
          <p className="break-words text-sm text-muted-foreground">{error}</p>
        </div>
        <Button onClick={() => void refresh()}>{uiT("再試行")}</Button>
      </div>
    </div></ScrollViewport>
  )
}
