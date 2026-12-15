// 実 SettingsPage を描画する。Tauri の IPC と、projects / secrets の context だけを差し替える（#242）。
import React, { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { ProjectsContext } from '../src/hooks/useProjects'
import { SecretsContext } from '../src/hooks/useSecrets'
import SettingsPage from '../src/pages/SettingsPage'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
globalThis.isTauri = true
mockIPC(() => null, { shouldMockEvents: true })
if (params.get('theme') === 'dark') document.documentElement.classList.add('dark')
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')
const projects = { projects: [], isLoading: false, error: null, removeProject: async () => {} }
// 利用者は接続先のキーを保存済み、という前提（Anthropic API Key の欄は今回変えない）。
const secrets = { exists: { anthropic_api_key: true }, isLoading: false, saveSecret: async () => {}, deleteSecret: async () => {} }
createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ProjectsContext.Provider value={projects}>
      <SecretsContext.Provider value={secrets}>
        <main className="h-screen overflow-y-auto bg-background text-foreground"><SettingsPage /></main>
      </SecretsContext.Provider>
    </ProjectsContext.Provider>
  </StrictMode>
)
