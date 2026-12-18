import { useEffect, useState, type ReactNode } from "react"
import { emitTo } from "@tauri-apps/api/event"
import { Check, ChevronDown } from "lucide-react"
import { AGENTS } from "@/components/ai-agent/agents"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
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
  "doberman-reflect": "議事録で確定した内容の反映",
  "project-restructure": "プロジェクトの再構成",
  "chat-title": "会話の題名生成"
}

type SaveState = { saving: boolean; pending: (value: boolean) => void }

export function StageModels({ initial, saving, pending, children }: SaveState & { initial: LlmBackend; children?: ReactNode }) {
  useUiTranslation()
  const [open, setOpen] = useState(false)
  const [backend, setBackend] = useState(initial)
  return (
    <details onToggle={e => setOpen(e.currentTarget.open)} className="border-t pt-3 text-sm">
      <summary className="cursor-pointer font-medium">{uiT("高度な設定")}</summary>
      {open && <>
        {children}
        <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-semibold">{uiT("モデル設定")}</h3>
          <div role="group" aria-label={uiT("編集先")} title={uiT("既定のプロバイダーは変わりません。")}
            className="flex rounded-lg bg-muted p-1">
            {(["claude", "codex"] as const).map(id =>
              <Button key={id} size="sm" variant="ghost" type="button"
                className="h-7 text-xs text-muted-foreground aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-sm"
                aria-pressed={id === backend} disabled={saving} onClick={() => setBackend(id)}>
                {id === "claude" ? "Claude" : "Codex"}
              </Button>)}
          </div>
        </div>
        <p className="mt-2 mb-3 text-xs text-muted-foreground">
          {uiT("変更は会話の再開を含む次回の実行から反映されます。青い印は個人指定です。")}
        </p>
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
  const [error, setError] = useState<{ id?: string; message: string } | null>(null)
  const [savingId, setSavingId] = useState("")
  useEffect(() => {
    let live = true
    listStageModels(REPO_ROOT, backend).then(data => { if (live) setRows(data) })
      .catch(err => { if (live) setError({ message: String(err) }) })
    return () => { live = false }
  }, [backend])
  useEffect(() => {
    let live = true
    availableModels(REPO_ROOT, backend).then(data => { if (live) setChoices(data) })
      .catch(() => { if (live) setChoices([]) })
    return () => { live = false }
  }, [backend, retry])

  async function save(id: string, value: string) {
    setSavingId(id)
    pending(true)
    setError(null)
    try {
      await setStageModel(REPO_ROOT, backend, id, value)
      // 表示値と出典は保存後の一覧から取得する。
      const [list, notification] = await Promise.allSettled([
        listStageModels(REPO_ROOT, backend),
        emitTo("main", "llm-backend-changed"),
      ])
      if (list.status === "fulfilled") {
        setRows(list.value)
      }
      if (list.status === "rejected" || notification.status === "rejected") {
        setError({ id, message: uiT("保存しましたが、表示を更新できませんでした。設定を開き直してください。") })
      }
    } catch (err) {
      setError({ id, message: String(err) })
    } finally {
      setSavingId("")
      pending(false)
    }
  }

  const groups = new Map<string, DoggiesModelEntry[]>()
  for (const row of rows ?? []) {
    const group = AGENTS.find(agent => agent.dogId === row.dog)?.dogId ?? "common"
    groups.set(group, [...(groups.get(group) ?? []), row])
  }

  return <>
    {choices === null ? <p role="status">{uiT("モデル候補を取得中…")}</p> :
      choices.length === 0 && <p role="status">{uiT("候補を取得できません。直接入力できます。")}
        <Button variant="link" size="sm" onClick={() => { setChoices(null); setRetry(retry + 1) }}>{uiT("再取得")}</Button>
      </p>}
    {error && !error.id && <p role="alert" className="text-destructive">{error.message}</p>}
    {!rows && !error && <p role="status">{uiT("現在の設定を読み込み中…")}</p>}
    {Array.from(groups, ([dog, entries]) => {
      const count = entries.filter(row => row.source === "user").length
      const avatar = AGENTS.find(agent => agent.dogId === dog)?.avatar
      return <details key={dog} open className="group border-t py-2">
        <summary className="flex cursor-pointer items-center gap-2 px-1 py-1.5 font-semibold">
          <img className="size-7 rounded-full bg-muted" src={avatar || "/avatars/doggies_logo.png"} alt="" />
          <span className="mr-auto capitalize">{dog === "common" ? uiT("共通") : dog}</span>
          {count > 0 && <span className="text-xs font-normal text-muted-foreground">
            {uiT("個人指定 {{n}} 件", { n: count })}
          </span>}
          <ChevronDown className="size-4 -rotate-90 group-open:rotate-0" />
        </summary>
        {entries.map(row => {
          const id = row.dog + "-" + row.stage
          return <ModelRow key={id} id={id} row={row} choices={choices}
            error={error?.id === id ? error.message : undefined}
            disabled={saving || !row.default_model} busy={savingId === id}
            save={value => void save(id, value)} />
        })}
      </details>
    })}
  </>
}

function ModelRow({ id, row, choices, error, disabled, busy, save }: {
  id: string
  row: DoggiesModelEntry
  choices: string[] | null
  error?: string
  disabled: boolean
  busy: boolean
  save: (value: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<string | null>(null)
  const label = uiT(stageLabels[id] ?? row.stage)
  const personal = row.source === "user"
  const current = personal ? row.model ?? "" : ""
  const value = draft?.trim() ?? ""
  const missing = (name?: string | null) => !!name && !!choices?.length && !choices.includes(name)
  const warning = "pb-1 text-right text-xs text-amber-700 dark:text-amber-400"

  function choose(model: string) {
    setOpen(false)
    if (!disabled && model !== current) save(model)
  }

  return <div className="rounded-md pr-1 pl-10 hover:bg-muted/60 has-[[data-state=open]]:bg-muted/60">
    <div className="flex min-h-9 items-center justify-between gap-2">
      <span>{label}</span>
      <Popover open={open} onOpenChange={next => { setDraft(null); setOpen(next) }}>
        <PopoverTrigger asChild>
          <button type="button" id={id} disabled={disabled}
            aria-label={[label, uiT(personal ? "指定" : "既定"), row.model].join(" ")}
            className="flex text-sm max-w-[60%] cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-muted-foreground hover:bg-accent disabled:cursor-default data-[personal=true]:font-semibold data-[personal=true]:text-sky-700 dark:data-[personal=true]:text-sky-300"
            data-personal={personal}>
            {personal && <span className="size-1.5 shrink-0 rounded-full bg-current" />}
            <span className="break-all">{busy ? uiT("設定を保存中…") : row.model ?? "—"}</span>
            <ChevronDown className="size-4 shrink-0" />
          </button>
        </PopoverTrigger>
        <PopoverContent align="end" collisionPadding={8} aria-label={label}
          className="max-h-(--radix-popover-content-available-height) max-w-[95vw] overflow-y-auto rounded-xl p-2 text-sm">
          {draft === null ? <>
            <button type="button" onClick={() => choose("")} aria-pressed={!personal}
              className="flex w-full items-center justify-between gap-2 rounded-md p-2 text-sm text-left hover:bg-accent">
              <span>{uiT("Doggies に任せる")}
                <span className="mt-1 block break-all text-xs text-muted-foreground">
                  {row.default_model} · {uiT("アプリの更新に追従")}
                </span>
              </span>
              {!personal && <Check className="size-4 shrink-0" />}
            </button>
            <div className="my-1 border-y py-1">
              {choices?.map(model =>
                <button type="button" key={model} aria-pressed={model === current}
                  onClick={() => choose(model)}
                  className="flex w-full items-center justify-between rounded-md px-2 py-1.5 text-sm text-left break-all hover:bg-accent aria-pressed:bg-sky-50 aria-pressed:text-sky-700 dark:aria-pressed:bg-sky-950 dark:aria-pressed:text-sky-300">
                  {model}{model === current && <Check className="size-4 shrink-0" />}
                </button>)}
            </div>
            <button type="button" className="w-full rounded-md p-2 text-sm text-left hover:bg-accent"
              onClick={() => setDraft(current)}>{uiT("その他を入力…")}</button>
          </> : <form className="space-y-2" onSubmit={e => { e.preventDefault(); if (value) choose(value) }}>
            <label className="block">{uiT("モデル名")}
              <Input autoFocus className="mt-1" value={draft} onChange={e => setDraft(e.target.value)} />
            </label>
            {missing(value) && <p role="status" className={warning}>
              {uiT("指定モデルが候補にありません。利用できるか確認してください。")}
            </p>}
            <div className="flex justify-end gap-1">
              <Button type="button" size="sm" variant="ghost" onClick={() => setDraft(null)}>{uiT("キャンセル")}</Button>
              <Button type="submit" size="sm" disabled={disabled || !value || value === current}>{uiT("保存")}</Button>
            </div>
          </form>}
        </PopoverContent>
      </Popover>
    </div>
    {error && <p role="alert" className="pb-1 text-right text-xs break-words text-destructive">{error}</p>}
    {missing(row.default_model) && <p role="status" className={warning}>{uiT("既定モデルが候補にありません。")}</p>}
    {missing(current) && current !== row.default_model && <p role="status" className={warning}>
      {uiT("指定モデルが候補にありません。利用できるか確認してください。")}
    </p>}
  </div>
}
