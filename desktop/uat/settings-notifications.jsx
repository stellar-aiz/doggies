// 実 SettingsPage を描画する。Tauri の IPC と、projects / secrets の context だけを差し替える（#2582）。
import React, { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { ProjectsContext } from '../src/hooks/useProjects'
import { SecretsContext } from '../src/hooks/useSecrets'
import SettingsPage from '../src/pages/SettingsPage'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
const permission = params.get('permission') || 'default'
const ask = params.get('ask') || 'granted'
window.notifUat = { calls: [] }
globalThis.isTauri = true
mockIPC((cmd) => {
  if (cmd.startsWith('notification_')) {
    window.notifUat.calls.push(cmd)
    if (permission === 'fail') throw new Error('ipc failed')
    const value = cmd === 'notification_enable' ? ask : permission
    return { stage: cmd.replace('notification_', ''), launch: 'app_bundle', backend: 'un', permission: value, fault: value === 'unsupported' ? 'precondition' : 'none' }
  }
  return null
}, { shouldMockEvents: true })

applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')
const projects = { projects: [{ path: '/tmp/uat/project', name: 'UAT プロジェクト' }], isLoading: false, error: null, removeProject: async () => {} }
const secrets = { exists: {}, isLoading: false, saveSecret: async () => {}, deleteSecret: async () => {} }
createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ProjectsContext.Provider value={projects}>
      <SecretsContext.Provider value={secrets}>
        <main className="min-h-screen bg-background text-foreground"><SettingsPage /></main>
      </SecretsContext.Provider>
    </ProjectsContext.Provider>
  </StrictMode>
)
