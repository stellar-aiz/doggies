import { applyLanguage, restoredLanguage } from "@/lib/i18n"
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './globals.css'
import { installNetworkDiagnostics, installRendererDiagnostics } from './lib/app-log'

import { installFileDropNavigationGuard } from './lib/file-drop'

import App from './App.tsx'
import SettingsApp from './SettingsApp.tsx'

const removeFileDropGuard = installFileDropNavigationGuard()
import.meta.hot?.dispose(removeFileDropGuard)

const removeDiagnostics = installRendererDiagnostics()
import.meta.hot?.dispose(removeDiagnostics)
const isSettingsWindow = new URLSearchParams(window.location.search).get('window') === 'settings'
if (!isSettingsWindow) {
  const removeNetworkDiagnostics = installNetworkDiagnostics()
  import.meta.hot?.dispose(removeNetworkDiagnostics)
}

// #950 で MSW/認証モックを撤去（バックエンド API サーバは存在せず、doggies CLI を
// spawn するだけの構成になったため、Service Worker 経由のモックは不要）。
applyLanguage(restoredLanguage().language)

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {isSettingsWindow ? <SettingsApp /> : <App />}
  </StrictMode>,
)
