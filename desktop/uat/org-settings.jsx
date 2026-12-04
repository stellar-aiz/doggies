// 実 ProjectSettingsDialog / CreateProjectDialog / ImportProjectDialog を描画する（#3149）。
// 案件一覧・設定の読み書き・作成・インポートは org-settings.config.mjs が実 CLI へ流す。
import React, { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { ProjectsProvider } from '../src/hooks/projects-provider'
import { useProjects } from '../src/hooks/useProjects'
import { ProjectTypeProvider } from '../src/hooks/project-type-provider'
import { ProjectSettingsDialog } from '../src/components/project-settings-dialog'
import { CreateProjectDialog } from '../src/components/create-project-dialog'
import { ImportProjectDialog } from '../src/components/import-project-dialog'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
globalThis.isTauri = true
// フォルダ選択は ?pick= のパスを返し、パスの連結は "/" で行う（macOS）。診断ログ等のその他の IPC は何もしない。
mockIPC((cmd, args) => {
  if (cmd === 'plugin:dialog|open') return params.get('pick')
  if (cmd === 'plugin:path|join') return args.paths.join('/')
  return null
}, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

function Page() {
  const { projects } = useProjects()
  const [active, setActive] = useState(null)
  const project = projects.find((p) => p.path === active)
  return (
    <main className="min-h-screen bg-background p-6 text-foreground">
      <div className="mb-4 flex gap-2">
        <CreateProjectDialog><button id="open-create" className="rounded border px-3 py-1">新規プロジェクト</button></CreateProjectDialog>
        <ImportProjectDialog><button id="open-import" className="rounded border px-3 py-1">インポート</button></ImportProjectDialog>
      </div>
      <table className="text-xs" id="projects">
        <tbody>
          {projects.filter((p) => /20261112_/.test(p.path)).map((p) => (
            <tr key={p.path} data-name={p.name}>
              <td className="pr-4">{p.name}</td>
              <td className="pr-4">org_id={p.org_id ?? '(空)'}</td>
              <td className="pr-4">org_name={JSON.stringify(p.org_name ?? null)}</td>
              <td><button className="rounded border px-2" data-settings={p.name} onClick={() => setActive(p.path)}>設定</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <ProjectSettingsDialog
        open={!!project}
        onOpenChange={(open) => !open && setActive(null)}
        projectDir={project?.path}
        orgId={project?.org_id}
        orgName={project?.org_name ?? null}
      />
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
