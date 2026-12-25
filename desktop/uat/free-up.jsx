// 「容量を減らす」ダイアログ（実 DobermanFreeUpDialog）を ?project= の案件で描画する（Issue #350）。調査の応答の
// 組み替え（?scan=）と、削除を実 CLI（fixture HOME）へ流すことは free-up.config.mjs が行う。閉じたら開き直せる。
import React, { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { DobermanFreeUpDialog } from '../src/components/ai-agent/doberman-free-up-dialog'
import { ProjectSettingsDialog } from '../src/components/project-settings-dialog'
import { ProjectTypeProvider } from '../src/hooks/project-type-provider'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
const project = params.get('project')
globalThis.isTauri = true
mockIPC(async () => null, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

function Page() {
  const [settings, setSettings] = useState(params.has('settings'))
  const [open, setOpen] = useState(!settings)
  return (
    <main className="min-h-screen bg-background p-4 text-foreground" data-project={project}>
      <button type="button" onClick={() => setOpen(true)}>容量を減らすを開く</button>
      <button type="button" onClick={() => setSettings(true)}>案件設定</button>
      {settings && <ProjectTypeProvider>
        <ProjectSettingsDialog open onOpenChange={setSettings} projectDir={project} />
      </ProjectTypeProvider>}
      {open && <DobermanFreeUpDialog projectDir={project} onClose={() => setOpen(false)} />}
    </main>
  )
}

createRoot(document.getElementById('root')).render(<StrictMode><Page /></StrictMode>)
