import { useState } from "react"
import { Check, ChevronDown, Mic, MonitorSpeaker, Volume2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { badgeVariants } from "@/components/ui/badge"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Notice } from "./notice"
import { cn } from "@/lib/utils"
import { uiMessage } from "@/lib/ui-message"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { peakLabel, type AudioCheck, type AudioCheckMode, type AudioSource, type AudioSelection, type SelectAudio } from "@/lib/shepherd-audio"

function Level({ peak }: { peak?: number | null }) {
  const label = peakLabel(peak)
  if (!label) return <span>{uiT("未測定")}</span>
  return (
    <span className="inline-flex items-center gap-1.5 tabular-nums">
      <span className="h-1.5 w-14 overflow-hidden rounded-full bg-muted-foreground/20">
        <span className="block h-full rounded-full bg-current" style={{ width: label === "<1%" ? "1%" : label }} />
      </span>
      {label}
    </span>
  )
}

// 音源名 → 利用者向けの名前。Core の AUDIO_SOURCE_LABELS（domain/shepherd/events.py）と同じ語に揃える。
const AUDIO_SOURCE_LABELS: Record<string, string> = { onsite: 'マイク', remote: 'PC音声', meeting: '会議音声' }
const audioSourceLabel = (source: string) => AUDIO_SOURCE_LABELS[source] ?? '会議音声'

export type AudioIndicatorState = 'active' | 'silent' | 'waiting' | 'stalled' | 'missing' | 'failed'
const WARNING_TONE = 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400'
const MUTED_TONE = 'bg-muted text-muted-foreground'
const AUDIO_INDICATOR: Record<AudioIndicatorState, { label: string; tone: string }> = {
  active: { label: '入力あり', tone: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400' },
  silent: { label: '静か', tone: MUTED_TONE },
  waiting: { label: '入力待ち', tone: WARNING_TONE },
  stalled: { label: '入力が途切れています', tone: WARNING_TONE },
  // マイクに音があるのに PC 音声が届かない（remote_audio_missing、#45）。対面会議では正常なので、
  // 警告色も直し方の案内も出さず、入力が無いことだけを示す（#417）。
  missing: { label: '入力なし', tone: MUTED_TONE },
  failed: { label: '取得失敗', tone: 'border-destructive/40 bg-destructive/5 text-destructive' },
}

type Reading = {
  source: string
  state: AudioIndicatorState
  peak?: number | null
  target?: string
  failure?: string
}

type Controls = {
  selection: AudioSelection
  select: SelectAudio
  result?: AudioCheck
  refresh: () => void
  busy: boolean
  error: string
}

export function AudioSourceChip({ input, controls, preview = false }: {
  input: Reading
  controls?: Controls
  preview?: boolean
}) {
  const [open, setOpen] = useState(false)
  const [changing, setChanging] = useState(false)
  const [changeError, setChangeError] = useState(false)
  const { source, state, peak, target, failure } = input
  const name = uiT(audioSourceLabel(source))
  const Icon = source === "onsite" ? Mic : MonitorSpeaker
  const label = preview && state === "waiting" ? uiT("未測定")
    : preview && state === "silent" ? uiT("無音") : uiT(AUDIO_INDICATOR[state].label)
  const title = target ? `${uiT("録音対象")}: ${target}` : undefined
  const description = `${name}: ${label}${title ? " (" + title + ")" : ""}`
  const style = cn(badgeVariants({ variant: "outline" }), "h-6 max-w-full gap-1.5 [&>svg]:size-3.5",
    preview && state === "waiting" ? MUTED_TONE : AUDIO_INDICATOR[state].tone)
  const content = <>
    <Icon />
    <span className="font-medium">{name}</span>
    {!preview && <span className="flex h-3 items-end gap-px">
      {[0, 1, 2].map(bar => (
        <span key={bar} className={cn("h-full w-0.5 origin-bottom rounded-full bg-current",
          state === "active" ? "motion-safe:animate-audio-bar" : "scale-y-[0.3] opacity-50")}
          style={state === "active" ? { animationDelay: `${bar * 0.18}s` } : undefined} />
      ))}
    </span>}
    <span>{label}</span>
    {(state === "active" || state === "silent") && <span className="tabular-nums">{peakLabel(peak)}</span>}
    {target && <span data-testid={`audio-target-${source}`} className="max-w-48 truncate opacity-80">· {target}</span>}
  </>
  if (!controls || (source !== "onsite" && source !== "remote")) return <>
    <span className={style} role="img" data-state={state} aria-label={description} title={title}>{content}</span>
    {failure && <Notice role="alert">
      {renderUiMessage(uiMessage("{{value0}}を取得できていません: {{value1}}", { value0: name, value1: failure }))}
    </Notice>}
  </>

  const { result, refresh, busy, select } = controls
  const change = async (id: string | null) => {
    setChanging(true)
    setChangeError(false)
    try {
      await select(source, id)
      setOpen(false)
    } catch { setChangeError(true) }
    finally { setChanging(false) }
  }
  return (
    <div className="min-w-0 max-w-full">
      <Popover open={open} onOpenChange={next => {
        setOpen(next)
        setChangeError(false)
        if (next && !result && !busy) refresh()
      }}>
        <PopoverTrigger type="button" className={cn(style, "h-7 cursor-pointer hover:ring-1 hover:ring-current")}
          aria-label={description} title={title}>
          {content}<ChevronDown className="shrink-0" />
        </PopoverTrigger>
        <PopoverContent align="start" collisionPadding={12} aria-label={name}
          className="max-h-[var(--radix-popover-content-available-height)] w-80 max-w-[calc(100vw-24px)] space-y-2 overflow-y-auto p-3 text-xs">
          <DeviceChoices controls={controls} source={source} preview={preview} failure={failure}
            changing={changing} change={change} />
          {changeError && <p role="alert" className="text-destructive">{uiT("音源を変更できませんでした")}</p>}
        </PopoverContent>
      </Popover>
      {!open && failure && <p role="alert" className="mt-1 break-words text-destructive">{failure}</p>}
    </div>
  )
}

// ポップオーバーを開いている間だけ、機器の候補を音源ごとに描画する。
function DeviceChoices({ controls, source, preview, failure, changing, change }: {
  controls: Controls
  source: AudioSource
  preview: boolean
  failure?: string
  changing: boolean
  change: (id: string | null) => void
}) {
  const { result, selection, refresh, busy, error } = controls
  const devices = result?.devices.filter(device => device.source === source) ?? []
  const selected = selection[source] ?? null
  const missing = selected && result && !devices.some(device => device.id === selected)
  const reason = failure || (!preview && result?.errors[source]) ||
    (missing && uiT("選択した機器が一覧にありません。接続を確認するか、自動に戻してください。"))
  return <>
    <div className="flex items-center justify-between">
      <strong>{uiT(audioSourceLabel(source))}</strong>
      <Button size="sm" variant="ghost" disabled={busy || changing} onClick={refresh}>{uiT("機器一覧を更新")}</Button>
    </div>
    {reason && <p role="alert" className="break-words text-destructive">{reason}</p>}
    {failure && !preview && <Button size="sm" variant="outline" disabled={busy || changing} onClick={() => change(selected)}>{uiT("再試行")}</Button>}
    <button type="button" aria-pressed={!selected} disabled={busy || changing} onClick={() => change(null)}
      className="flex w-full items-center gap-2 rounded px-2 py-2 text-left hover:bg-muted aria-pressed:bg-muted">
      <Check className={cn("size-4", selected && "invisible")} />{selected ? uiT("自動に戻す") : uiT("自動")}
    </button>
    <p className="border-t pt-2 text-right text-muted-foreground">{uiT("機器の音量（一覧取得時）")}</p>
    {devices.map(device => (
      <button key={device.id} type="button" aria-pressed={selected === device.id} disabled={busy || changing}
        onClick={() => change(device.id)}
        className="flex w-full items-center gap-2 rounded px-2 py-2 text-left hover:bg-muted aria-pressed:bg-muted">
        <Check className={cn("size-4 shrink-0", selected !== device.id && "invisible")} />
        <span className="min-w-0 flex-1 break-words">{device.name}{device.default && uiT("（既定）")}
          {preview && device.id === result?.inputs[source]?.id && <span className="ml-1 text-muted-foreground">{uiT("取得先")}</span>}
        </span>
        <Level peak={device.peak} />
      </button>
    ))}
    {busy ? <p role="status">{uiT("機器を確認中…")}</p>
      : !devices.length && !reason && !error && <p>{uiT("候補がありません")}</p>}
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {!preview && <p className="border-t pt-2 text-muted-foreground">{uiT("選択はこの会議だけに適用されます。Windows の既定の機器は変更しません。")}</p>}
  </>
}

// 列挙と確認は両音源で一度だけ実行する。会議中の実収音はセッションの通知だけを使う。
export function AudioCheckPanel({ check, busy, selection, select, live }: {
  check: (mode: AudioCheckMode, selection?: AudioSelection) => Promise<AudioCheck>
  busy?: AudioCheckMode | null
  selection: AudioSelection
  select: SelectAudio
  live?: Reading[]
}) {
  const [result, setResult] = useState<AudioCheck>()
  const [error, setError] = useState("")
  const measure = async (mode: AudioCheckMode) => {
    setError("")
    try {
      const next = await check(mode, selection)
      // 一覧更新は再測定ではない。測定時の取得先がまだ存在する場合だけ結果を残す。
      if (mode === "devices" && result && !live) {
        const inputs = { ...next.inputs }
        for (const source of ["onsite", "remote"] as const) {
          const previous = result.inputs[source]
          if (previous?.id && !next.errors[source] && previous.state !== "failed" &&
            next.devices.some(device => device.source === source && device.id === previous.id)) {
            inputs[source] = previous
          }
        }
        setResult({ ...next, inputs })
      } else setResult(next)
    } catch {
      setResult(undefined)
      setError(uiT("音源を確認できませんでした。機器の接続を確認してください。"))
    }
  }
  const change: SelectAudio = async (source, id) => {
    await select(source, id)
    if (live || !result) return
    const inputs = { ...result.inputs }
    const errors = { ...result.errors }
    delete inputs[source]
    delete errors[source]
    delete errors.tone
    setResult({ ...result, inputs, errors })
  }
  const controls = { result, selection, select: change, refresh: () => measure("devices"), busy: !!busy, error }
  if (live) return live.map(input => <AudioSourceChip key={input.source} input={input} controls={controls} />)
  return (
    <details className="rounded-lg bg-muted/50 px-3 py-2 text-xs">
      <summary className="cursor-pointer font-medium">{uiT("音源を確認")}</summary>
      <p className="my-2 text-muted-foreground">{uiT("選択はこの会議だけに適用されます。Windows の既定の機器は変更しません。")}</p>
      <div className="flex flex-wrap items-start gap-2">
        {(["onsite", "remote"] as const).map(source => {
          const input = result?.inputs[source]
          const target = input?.name || (selection[source]
            ? result?.devices.find(d => d.source === source && d.id === selection[source])?.name || uiT("固定した機器")
            : uiT("自動"))
          return <AudioSourceChip key={source} preview controls={controls}
            input={{ source, target, state: input?.state ?? "waiting", peak: input?.peak, failure: result?.errors[source] }} />
        })}
      </div>
      <p className="my-2 text-muted-foreground">{uiT("確認中に話してください。音声は保存されません。テスト音は既定の出力先で短く鳴ります。")}</p>
      <div className="flex flex-wrap gap-1.5">
        <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("test")}>{uiT("発声を確認")}</Button>
        <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("tone")}><Volume2 />{uiT("テスト音を鳴らす")}</Button>
      </div>
      <div aria-live="polite" className="mt-2 space-y-2">
        {busy && busy !== "devices" && <p>{uiT("収音を確認中…")}</p>}
        {(error || result?.errors.tone) && <p role="alert" className="text-destructive">{error || result?.errors.tone}</p>}
        <p className="text-muted-foreground">{uiT("チップには実収音を表示します。機器の音量はチップを開いて確認できます。")}</p>
      </div>
    </details>
  )
}
