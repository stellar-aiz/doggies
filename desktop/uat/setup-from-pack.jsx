// 実 SetupProvider と同意ダイアログ・進捗表示、または実 SettingsPage を描画する（#55）。
import React, { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { ProjectsContext } from '../src/hooks/useProjects'
import { SecretsContext } from '../src/hooks/useSecrets'
import { SetupProvider } from '../src/hooks/setup-provider'
import { SetupConsentDialog } from '../src/components/setup-consent-dialog'
import { SetupProgressIndicator } from '../src/components/setup-progress-indicator'
import SettingsPage from '../src/pages/SettingsPage'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
globalThis.isTauri = true
mockIPC(() => null, { shouldMockEvents: true })
try { localStorage.removeItem('doggies-setup-consent-v2') } catch {}
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

const projects = { projects: [], isLoading: false, error: null, removeProject: async () => {} }
const secrets = { exists: {}, isLoading: false, saveSecret: async () => {}, deleteSecret: async () => {} }
const view = params.get('view') || 'dialog'
createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ProjectsContext.Provider value={projects}>
      <SecretsContext.Provider value={secrets}>
        {view === 'settings'
          ? <main className="min-h-screen bg-background text-foreground"><SettingsPage /></main>
          : (
            <SetupProvider>
              <main className="min-h-screen bg-background p-4 text-foreground">
                <p className="text-sm text-muted-foreground">doggies（UAT: 初回起動）</p>
                <SetupProgressIndicator />
              </main>
              <SetupConsentDialog />
            </SetupProvider>
          )}
      </SecretsContext.Provider>
    </ProjectsContext.Provider>
  </StrictMode>
)
