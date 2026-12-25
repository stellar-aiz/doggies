import { spawnOneShot } from "./doggies-oneshot"
import { REPO_ROOT } from "./repoRoot"

export type SpeechCandidate = {
  id: string
  repo: string
  revision: string
  languages: string[]
  size: number
  prefix: string
  license: string
  loader: string
}
export type SpeechRow = SpeechCandidate & { kind: "standard" | "added" | "old"; ready: boolean }
export type SpeechInventory = { rows: SpeechRow[]; selected: Record<string, string> }

export function speechModels<T = SpeechInventory>(
  action: "list" | "inspect" | "install" | "cancel" | "remove" | "choose",
  request: Record<string, string> = {},
  progress?: (percent: number) => void,
) {
  return spawnOneShot<T>(REPO_ROOT, ["settings", "speech-models", action, "--json"],
    "音声モデルの操作が完了しませんでした。", (event) => {
      if (event.event !== "settings_value" || !event.payload.value) return
      try {
        const result = JSON.parse(event.payload.value)
        if (event.payload.key === "speech.progress") progress?.(result)
        if (event.payload.key === "speech.models") return { value: result as T }
      } catch {
        return { error: new Error("音声モデルの状態を読み取れません。") }
      }
    }, action === "list" ? {} : { stdinLine: JSON.stringify(request) })
}
