// 設定画面の「ファイルから入れる」（#55。#59 でパックの plugins/ の plugin も入る）。設定ウィンドウは main の SetupProvider を持たないので、
// 依存パックから入れる 1 回分の進み具合をここで持つ。照合・配置・RunLog は Core（`doggies deps ensure --pack`）が行う。
// 短時間で終わる取得で、会話の稼働（AgentRuns）には数えない（main の SetupProvider の取得と同じ扱い）。
import { useCallback, useState } from "react"
import { chooseDirectory } from "@/lib/dialog"
import { REPO_ROOT } from "@/lib/repoRoot"
import {
  applySetupEvent,
  initialSetupState,
  installedPlugins,
  isModelAsset,
  runSetupFromPack,
  type SetupState,
} from "@/lib/setup"

export function useInstallFromPack(onFinished: () => void) {
  const [state, setState] = useState<SetupState>(initialSetupState)
  const [spawnError, setSpawnError] = useState<string | null>(null)
  // この run でモデルを実際に写したか（#59）。揃っていたモデルは asset_queued だけで completed になり、
  // SetupState の終端では写したモデルと見分けられないので、asset_download_completed を見て持つ。
  const [modelsInstalled, setModelsInstalled] = useState(false)

  const install = useCallback(async () => {
    const folder = await chooseDirectory()
    if (folder === null) return
    setSpawnError(null)
    setModelsInstalled(false)
    setState({ ...initialSetupState, phase: "running" })
    try {
      await runSetupFromPack(folder, {
        repoRoot: REPO_ROOT,
        onEvent: (envelope) => {
          if (envelope.event === "asset_download_completed" && isModelAsset(envelope.payload.asset)) {
            setModelsInstalled(true)
          }
          setState((prev) => applySetupEvent(prev, envelope))
        },
        onError: (error) => setSpawnError(String(error)),
        onClose: () => {
          setState((prev) => (prev.phase === "running" ? { ...prev, phase: "failed" } : prev))
          onFinished()
        },
      })
    } catch (error) {
      setSpawnError(error instanceof Error ? error.message : String(error))
      setState((prev) => ({ ...prev, phase: "failed" }))
    }
  }, [onFinished])

  const errors = Object.values(state.assets).flatMap((asset) => (asset.error ? [asset.error] : []))
  const failure = spawnError ?? (errors.join(" / ") || "unknown")
  // 依存パックの plugins/ から入れた plugin（#59）。名前と版を結果に出す。
  const plugins = installedPlugins(state.assets)
  return { phase: state.phase, failure, plugins, modelsInstalled, install }
}
