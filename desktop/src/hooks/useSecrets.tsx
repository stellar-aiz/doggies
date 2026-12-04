import { createContext, useContext } from "react"

// slack_app_token は #1223（serve廃止）で消費先が消え、#1233 でフィールド自体を削除した。
// claude_code_oauth_token は #1903: `claude setup-token` が発行する回転しない長命 OAuth トークン。
// 内蔵の credential key を扱う。
// 宣言された key が保存先として許されるかは Rust host が判定する（登録されていない key は拒否）。
export type SecretKey = string

export type SecretsContextType = {
  // 各シークレットが設定済みかどうかのみ保持する。値自体は保持しない
  // （#951 修正提案「値は renderer に保持せず host 側で書き込む」）。
  exists: Record<SecretKey, boolean | undefined>
  isLoading: boolean
  saveSecret: (key: SecretKey, value: string) => Promise<void>
  deleteSecret: (key: SecretKey) => Promise<void>
}

// SecretsProvider は secrets-provider.tsx に分離（コンポーネントと非コンポーネントの混在 export を避ける）。
export const SecretsContext = createContext<SecretsContextType | null>(null)

export function useSecrets() {
  const context = useContext(SecretsContext)
  if (!context) {
    throw new Error("useSecrets must be used within SecretsProvider")
  }
  return context
}
