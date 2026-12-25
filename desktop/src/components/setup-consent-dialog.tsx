import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useState } from "react"
import { useSetupState } from "@/hooks/useSetupState"
import { chooseDirectory } from "@/lib/dialog"
import { isFatBuild } from "@/lib/build-channel"
import { Button } from "@/components/ui/button"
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

// 初回起動時の同意プロンプト（#952 AC-1）。承諾されるまで shepherd 側の DL は開始しない。
//
// 「あとで」（#1009）: このダイアログは App ルート直下に無条件マウントされ、consentGiven が
// false の間は Radix AlertDialog の仕様上 Esc/外側クリックでも閉じられず全画面をブロックする
// （進捗支援AI・作業支援AI タブも含む）。dismissed はセッション内のみの component state で
// 十分（次回起動時にまた聞かれる、で問題ない。#1009 意思決定#2: 永続化するとダウンロードを
// 永久に回避できてしまう）。
//
// 「ファイルから入れる」（#55）: 回線の細い現場向けに、配られたフォルダ（依存パック）からモデルを入れる。
// フォルダ選択を取り消したら、ダイアログに戻る（何も始めない）。
//
// fat のビルドでは出さない。依存はインストーラに入っていて、利用の許諾が通った後に
// ActivationGate が同梱の依存パックから入れる。
export function SetupConsentDialog() {
  useUiTranslation()
  const { consentGiven, giveConsent, installFromPack } = useSetupState()
  const [dismissed, setDismissed] = useState(false)
  const [choosing, setChoosing] = useState(false)

  const chooseFolder = async () => {
    setChoosing(true)
    try {
      const pack = await chooseDirectory()
      if (pack !== null) installFromPack(pack)
    } finally {
      setChoosing(false)
    }
  }

  return (
    <AlertDialog open={!isFatBuild && !consentGiven && !dismissed}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{uiT("AI のセットアップ")}</AlertDialogTitle>
          <AlertDialogDescription>
            {uiT("情報収集AI で議事録を作るには、日英の音声認識モデル（Haas・Parakeet、計約 1,274 MiB）が必要です。どちらの方法で入れますか。各 AI との対話は、完了を待たずに始められます。")}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel onClick={() => setDismissed(true)}>{uiT("あとで")}</AlertDialogCancel>
          <Button type="button" variant="outline" disabled={choosing} onClick={() => void chooseFolder()}>
            {uiT("ファイルから入れる")}</Button>
          <AlertDialogAction onClick={giveConsent}>{uiT("ダウンロードする")}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
