import { invoke } from "@tauri-apps/api/core"

export function openSettingsWindow(): Promise<void> {
  return invoke("open_settings_window")
}
