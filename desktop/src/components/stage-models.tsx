import { useEffect, useState } from "react"
import { emitTo } from "@tauri-apps/api/event"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { translate as uiT } from "@/lib/i18n"
import { availableModels, listStageModels, type DoggiesModelEntry } from "@/lib/models"
import { REPO_ROOT } from "@/lib/repoRoot"
import { setStageModel, type LlmBackend } from "@/lib/user-settings"

const stageLabels: Record<string, string> = {
  "shepherd-pre-meeting": "会議前の背景整理",
  "shepherd-backyard-chat": "会議中のチャット",
  "shepherd-post-meeting": "議事録作成",
  "shepherd-meeting-diagram": "会議の図解",
  "shepherd-lead": "会議準備",
  "shepherd-correct": "議事録の修正",
  "shepherd-doctor": "セットアップ診断",
  "shepherd-doctor-github-issue": "診断結果の起票",
  "husky-chat": "チャット",
  "doberman-reframe": "文脈メンテ",
  "doberman-digest": "議事録の要約",
  "doberman-tag-minutes": "議事録のタグ付け",
  "doberman-tag-work": "作業のタグ付け",
  "doberman-tag-data": "データのタグ付け",
  "doberman-tag-data-folder": "フォルダーのタグ付け",
  "doberman-bury": "整理先の判定",
  "project-restructure": "プロジェクトの再構成",
  "chat-title": "会話の題名生成"
}

type SaveState = { saving: boolean; pending: (value: boolean) => void }

export function StageModels({ initial, saving, pending }: SaveState & { initial: LlmBackend }) {
  useUiTranslation()
  const [open, setOpen] = useState(false)
  const [backend, setBackend] = useState(initial)
  return (
    <details onToggle={e => setOpen(e.currentTarget.open)} className="border-t pt-3 text-sm">
      <summary className="cursor-pointer font-medium">{uiT("高度な設定")}</summary>
      {open && <>
        <p className="mt-3 text-xs text-muted-foreground">
          {uiT("Doggies は処理ごとに適したモデルを指定しています。アプリの更新に伴い、指定モデルが変わることがあります。")}
        </p>
        <p className="mt-1 text-xs text-muted-foreground">
          {uiT("編集先を選んでも既定のプロバイダーは変わりません。保存したモデルは会話の再開を含む次回の実行から使います。")}
        </p>
        <div className="my-3 flex items-center gap-2">
          {uiT("編集先")}
          {(["claude", "codex"] as const).map(id =>
            <Button key={id} size="sm" variant={id === backend ? "default" : "outline"}
              aria-pressed={id === backend} disabled={saving} onClick={() => setBackend(id)}>
              {id === "claude" ? "Claude" : "Codex"}
            </Button>)}
        </div>
      </>}
      {(open || saving) && <ModelList key={backend} backend={backend} saving={saving}
        pending={pending} />}
    </details>
  )
}

function ModelList({ backend, saving, pending }: SaveState & { backend: LlmBackend }) {
  useUiTranslation()
  const [rows, setRows] = useState<DoggiesModelEntry[] | null>(null)
  const [choices, setChoices] = useState<string[] | null>(null)
  const [retry, setRetry] = useState(0)
  const [error, setError] = useState("")
  const [draft, setDraft] = useState<Record<string, { manual: boolean; model: string }>>({})
  useEffect(() => {
    let live = true
    listStageModels(REPO_ROOT, backend).then(data => { if (live) setRows(data) })
      .catch(err => { if (live) setError(String(err)) })
    return () => { live = false }
  }, [backend])
  useEffect(() => {
    let live = true
    availableModels(REPO_ROOT, backend).then(data => { if (live) setChoices(data) })
      .catch(() => { if (live) setChoices([]) })
    return () => { live = false }
  }, [backend, retry])

  async function save(id: string, value: string) {
    pending(true)
    setError("")
    try {
      await setStageModel(REPO_ROOT, backend, id, value)
      // 表示値と出典は保存後の一覧から取得し、ほかの行の編集中の値を保つ。
      const [list, notification] = await Promise.allSettled([
        listStageModels(REPO_ROOT, backend),
        emitTo("main", "llm-backend-changed"),
      ])
      if (list.status === "fulfilled") {
        setRows(list.value)
        setDraft(old => {
          const next = { ...old }
          delete next[id]
          return next
        })
      }
      if (list.status === "rejected" || notification.status === "rejected") {
        setError(uiT("保存しましたが、表示を更新できませんでした。設定を開き直してください。"))
      }
    } catch (err) {
      setError(String(err))
    } finally {
      pending(false)
    }
  }

  return <>
    {choices === null ? <p role="status">{uiT("モデル候補を取得中…")}</p> :
      choices.length === 0 && <p role="status">{uiT("候補を取得できません。直接入力できます。")}
        <Button variant="link" size="sm" onClick={() => { setChoices(null); setRetry(retry + 1) }}>{uiT("再取得")}</Button>
      </p>}
    {error && <p role="alert" className="text-destructive">{error}</p>}
    <datalist id="stage-models">{choices?.map(value => <option key={value} value={value} />)}</datalist>
    {!rows && !error && <p role="status">{uiT("現在の設定を読み込み中…")}</p>}
    {rows?.map((row, i) => {
      const id = row.dog + "-" + row.stage
      const current = row.source === "user" ? row.model ?? "" : ""
      const { manual, model } = draft[id] ?? { manual: !!current, model: current }
      const value = manual ? model.trim() : ""
      const label = uiT(stageLabels[id] ?? row.stage)
      const missing = (name: string | null | undefined) => !!name && !!choices?.length && !choices.includes(name)
      const edit = (manual: boolean, model: string) => setDraft(old => ({ ...old, [id]: { manual, model } }))
      return <div key={id}>
        {rows[i - 1]?.dog !== row.dog && <h3 className="mt-4 font-semibold capitalize">{row.dog}</h3>}
        <fieldset className="mt-3 min-w-0 space-y-2 border-b pb-3" disabled={saving || !row.default_model}>
          <legend className="mb-2 font-medium">{label}</legend>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-2">
              <input type="radio" name={id} checked={!manual} onChange={() => edit(false, model)} />
              {uiT("Doggies に任せる")}
              <span className="break-all text-xs text-muted-foreground">{row.default_model ?? "—"}</span>
            </label>
            {missing(row.default_model) && <span className="text-xs text-amber-700 dark:text-amber-400">
              {uiT("既定モデルが候補にありません。")}
            </span>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-2">
              <input type="radio" name={id} checked={manual} onChange={() => edit(true, model)} />
              {uiT("自分で指定する")}
            </label>
            <Input id={id} className="min-w-32 flex-1" list="stage-models" value={model}
              aria-label={label} placeholder={uiT("モデル名を選択または入力")}
              disabled={!manual} onChange={e => edit(true, e.target.value)} />
            <Button size="sm" disabled={(manual && !value) || value === current}
              onClick={() => void save(id, value)}>{uiT("保存")}</Button>
          </div>
          {manual && missing(value) && value !== row.default_model &&
            <p className="text-xs text-amber-700 dark:text-amber-400" role="status">
              {uiT("指定モデルが候補にありません。利用できるか確認してください。")}
            </p>}
        </fieldset>
      </div>
    })}
  </>
}
