import { createContext, useContext } from "react"
import type { SetupRunKey, SetupState } from "@/lib/setup"

export type SetupContextType = {
  // 実行（犬）ごとの状態をそのまま配る（#1573）。進捗表示のために 1 つへ畳むのは消費側
  // （SetupProgressIndicator）の責務で、能力ゲートはその犬自身の状態だけを見る。畳んだ値を
  // context に置くと、犬 A のアセット失敗が犬 B の起動を止めてしまう。
  states: Record<SetupRunKey, SetupState>
  consentGiven: boolean
  giveConsent: () => void
  // ダウンロードの代わりに、選んだフォルダ（依存パック）から音声認識モデルを入れる（#55）。同意も兼ねる。
  installFromPack: (pack: string) => void
}

// SetupProvider は setup-provider.tsx に分離（コンポーネントと非コンポーネントの混在 export を避ける）。
export const SetupContext = createContext<SetupContextType | null>(null)

export function useSetupState() {
  const context = useContext(SetupContext)
  if (!context) {
    throw new Error("useSetupState must be used within SetupProvider")
  }
  return context
}
