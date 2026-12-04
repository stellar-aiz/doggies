// 実 RosterImportDialog（#3621）と、取り込みの欄を取り除いたプロジェクト設定を、fixture の案件ごとに描画する。名簿の読み取りと取り込みは
// roster-import.config.mjs が実 CLI（fixture HOME）へ流す。フォルダ選択は ?pick= の値を返す。
import React, { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { Users } from 'lucide-react'
import { applyLanguage } from '../src/lib/i18n'
import * as doggies from '../src/lib/doggies'
import { ProjectsProvider } from '../src/hooks/projects-provider'
import { ProjectTypeProvider } from '../src/hooks/project-type-provider'
import { useProjects } from '../src/hooks/useProjects'
import { ProjectSettingsDialog } from '../src/components/project-settings-dialog'
import { RosterImportDialog } from '../src/components/roster-import-dialog'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
globalThis.isTauri = true
mockIPC(async (cmd, args) => {
  if (cmd === 'plugin:dialog|open') return params.get('pick')
  if (cmd === 'read_project_file_for_edit') {
    const response = await fetch('/__uat/read', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-uat-token': doggies.UAT_TOKEN },
      body: JSON.stringify({ projectDir: args.projectDir, relPath: args.relPath }),
    })
    if (!response.ok) throw { kind: 'path', message: `uat read: ${response.status}` }
    return response.json()
  }
  return null
}, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

function Page() {
  const { projects } = useProjects()
  const [active, setActive] = useState(null)
  const project = projects.find((p) => p.path === active)
  return (
    <main className="min-h-screen bg-background p-6 text-foreground">
      <table className="text-sm" id="projects">
        <tbody>
          {projects.filter((p) => p.name.startsWith('roster-import')).map((p) => (
            <tr key={p.path} data-name={p.name}>
              <td className="pr-4">{p.name}</td>
              <td>
                <RosterImportDialog projectDir={p.path} projectName={p.name}>
                  <button data-open={p.name} className="inline-flex items-center gap-1 rounded border px-3 py-1"><Users className="h-4 w-4" />名簿を取り込む</button>
                </RosterImportDialog>
              </td>
              <td className="pl-2"><button className="rounded border px-3 py-1" data-settings={p.name} onClick={() => setActive(p.path)}>設定</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <ProjectSettingsDialog open={!!project} onOpenChange={(open) => !open && setActive(null)} projectDir={project?.path} orgId={project?.org_id} orgName={project?.org_name ?? null} />
    </main>
  )
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ProjectsProvider>
      <ProjectTypeProvider><Page /></ProjectTypeProvider>
    </ProjectsProvider>
  </StrictMode>
)
