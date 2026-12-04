import { useCallback, useEffect, useState } from "react"
import { FileText } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useActiveProject } from "@/components/layout"
import { REPO_ROOT } from "@/lib/repoRoot"
import { type LauncherFiles, findLauncherFiles } from "@/lib/launcher-files"
import { LauncherFrame } from "@/components/ai-agent/launcher-frame"
import { LauncherInputs } from "@/components/ai-agent/launcher-inputs"
import { RoutineFolderPicker } from "./routine-folder-picker"
import { MarkdownDoc } from "./markdown-doc"
import { useProjectFile } from "@/hooks/use-project-file"
import { EmptyNote, LoadingNote } from "./doc-note"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { useLauncherAttachments } from "@/components/ai-agent/launcher-attachments"

export type FilesSource = { kind: "routine" } | { kind: "plugin"; files: LauncherFiles }

function ReadOnlyPreview({ projectDir, path }: { projectDir: string | undefined; path: string }) {
  const [open, setOpen] = useState(false)
  const file = useProjectFile(projectDir, path)
  if (file.status === "loading") return <LoadingNote>{uiT("{{file}} を読み込んでいます…", { file: path })}</LoadingNote>
  if (file.status === "error") return <EmptyNote>{uiT("{{file}} を読み込めませんでした。右のプロジェクトツリーから直接ご確認ください。", { file: path })}</EmptyNote>
  return <>
    <MarkdownDoc filename={path} value={file.text} defaultOpen onOpen={() => setOpen(true)} />
    {open && projectDir && <MarkdownPreviewDialog projectDir={projectDir} relPath={path} open onOpenChange={setOpen} readOnly source="files-launcher" />}
  </>
}

function PluginFiles({ spec, onSelect }: {
  spec: LauncherFiles
  onSelect: (projectDir: string, path: string | null) => void
}) {
  const projectDir = useActiveProject()?.path
  const [loaded, setLoaded] = useState<{ projectDir: string; paths: string[] }>()
  const [selection, setSelection] = useState<{ projectDir: string; path: string | null }>()
  useEffect(() => {
    if (!projectDir) return
    let cancelled = false
    findLauncherFiles(REPO_ROOT, projectDir, spec).then((paths) => {
      if (!cancelled) { setLoaded({ projectDir, paths }); setSelection({ projectDir, path: paths[0] ?? null }); onSelect(projectDir, paths[0] ?? null) }
    }).catch(() => { if (!cancelled) { setLoaded({ projectDir, paths: [] }); onSelect(projectDir, null) } })
    return () => { cancelled = true }
  }, [projectDir, spec, onSelect])
  const found = loaded && loaded.projectDir === projectDir ? loaded.paths : undefined
  const selected = selection && selection.projectDir === projectDir ? selection.path : null
  const current = found?.includes(selected ?? "") ? selected : found?.[0]
  return <>
    {found === undefined ? <LoadingNote>{uiT("ファイルを探しています…")}</LoadingNote>
      : found.length === 0 ? <EmptyNote>{uiT("対象ファイルが見つかりませんでした。")}</EmptyNote>
      : <div className="space-y-2">
          <p className="text-sm">{uiT("確認するファイルを選んでください。")}</p>
          {found.map((path) => <button type="button" key={path} onClick={() => { setSelection({ projectDir: projectDir!, path }); onSelect(projectDir!, path) }} aria-pressed={path === current}
            className="block w-full rounded-lg border border-border px-3 py-2 text-left text-sm aria-pressed:border-primary aria-pressed:bg-accent">{path}</button>)}
          {current && <ReadOnlyPreview projectDir={projectDir} path={current} />}
        </div>}
  </>
}

/** Free request plus a constrained project-file view. The source owns discovery and continuation. */
export function FilesLauncher({ title, source, question, placeholder, localizeCopy = false, fired, onRoutineRun, onRoutineCreate, onPluginSubmit }: {
  title: string; source: FilesSource; question?: string; placeholder?: string; localizeCopy?: boolean; fired?: boolean
  onRoutineRun?: (path: string, request: string) => void
  onRoutineCreate?: (request: string) => void
  onPluginSubmit?: (request: string, selected?: string) => void
}) {
  useUiTranslation()
  const attachments = useLauncherAttachments()
  const [request, setRequest] = useState("")
  const projectDir = useActiveProject()?.path
  const [selection, setSelection] = useState<{ projectDir: string; path: string | null }>()
  const selected = selection && selection.projectDir === projectDir ? selection.path : null
  const onSelect = useCallback((dir: string, path: string | null) => setSelection({ projectDir: dir, path }), [])
  return <LauncherFrame icon={FileText} title={localizeCopy ? uiT(title) : title}
    action={source.kind === "plugin" ? uiT("開始する") : undefined} fired={fired}
    disabled={source.kind === "plugin" && (!selection || selection.projectDir !== projectDir || (source.files.selectionRequired && !selected))}
    onSubmit={source.kind === "plugin" ? () => onPluginSubmit?.(request, source.files.selectionRequired ? selected ?? undefined : undefined) : undefined}>
    <LauncherInputs request={request} onRequestChange={setRequest} question={question}
      placeholder={source.kind === "routine" ? "依頼内容を入力してください" : placeholder}
      localizeCopy={localizeCopy} requestMark={source.kind === "routine" ? null : "optional"} />
    {source.kind === "routine" && <RoutineFolderPicker embedded createDisabled={!request.trim() || attachments?.unready} onRun={(path) => onRoutineRun?.(path, request)}
      onCreate={() => onRoutineCreate?.(request)} />}
    {source.kind === "plugin" && <PluginFiles spec={source.files} onSelect={onSelect} />}
  </LauncherFrame>
}
