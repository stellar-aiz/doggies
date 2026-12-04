import { useState, useCallback, useEffect, useMemo, useRef, type ReactNode } from "react"
import { secretExists, saveSecret as saveSecretImpl, deleteSecret as deleteSecretImpl } from "@/lib/secrets"
import { CORE_SECRET_KEYS } from "@/lib/secret-keys"
import { SecretsContext, type SecretKey, type SecretsContextType } from "@/hooks/useSecrets"

export function SecretsProvider({ children }: { children: ReactNode }) {
  const [exists, setExists] = useState<Record<SecretKey, boolean | undefined>>(
    () => Object.fromEntries(CORE_SECRET_KEYS.map((key) => [key, false]))
  )
  const [coreLoading, setCoreLoading] = useState(true)
  const startedRef = useRef(false)
  useEffect(() => {
    // StrictMode の mount→cleanup→mount 二重実行で keychain IPC が倍化しない
    // ようガードする（projects-provider.tsx/setup-provider.tsx と同じ規約、#950/#952）。
    if (startedRef.current) return
    startedRef.current = true

    // secretExists(key) はエラー時に同期的に例外を投げうる（invoke() が Tauri 外
    // 実行時に同期 throw するため）。map() の外（Promise チェーンに入る前）で
    // 起きる同期例外は .catch() では拾えないので、各呼び出しを async 関数で
    // ラップして必ず Promise 化した上で、全体を try/catch する
    // （#950/#952 と同種の unhandled rejection を避けるため）。
    const loadAll = async () => {
      const entries = await Promise.all(
        CORE_SECRET_KEYS.map(async (key): Promise<[SecretKey, boolean]> => [key, await secretExists(key)])
      )
      setExists((prev) => ({ ...prev, ...Object.fromEntries(entries) }))
    }
    loadAll()
      .catch(() => {})
      .finally(() => setCoreLoading(false))
  }, [])

  const saveSecret = useCallback(async (key: SecretKey, value: string) => {
    await saveSecretImpl(key, value)
    setExists((prev) => ({ ...prev, [key]: true }))
  }, [])

  const deleteSecret = useCallback(async (key: SecretKey) => {
    await deleteSecretImpl(key)
    setExists((prev) => ({ ...prev, [key]: false }))
  }, [])

  const isLoading = coreLoading

  const value = useMemo<SecretsContextType>(
    () => ({ exists, isLoading, saveSecret, deleteSecret }),
    [exists, isLoading, saveSecret, deleteSecret]
  )

  return <SecretsContext.Provider value={value}>{children}</SecretsContext.Provider>
}
