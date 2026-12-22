import { useState } from "react"
import { Mic, MonitorSpeaker, Volume2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { translate as uiT } from "@/lib/i18n"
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

function SourceCheck({ result, source }: { result: AudioCheck; source: AudioSource }) {
  const devices = result.devices.filter(device => device.source === source)
  const input = result.inputs[source]
  const Icon = source === "onsite" ? Mic : MonitorSpeaker
  const failed = input?.state === "failed"
  return (
    <section className="space-y-1.5 rounded-lg border bg-background p-2.5">
      <h4 className="flex items-center gap-1.5 font-medium">
        <Icon className="size-3.5" />{source === "onsite" ? uiT("マイク") : uiT("PC音声")}
        <span className="ml-auto font-normal text-muted-foreground">{uiT("機器の音量")}</span>
      </h4>
      {devices.map(device => (
        <div key={device.id} className="flex items-center justify-between gap-2 text-muted-foreground">
          <span className="min-w-0 break-words">{device.name} {device.default && uiT("（既定）")}
            {device.id === input?.id && <span className="ml-1 rounded bg-muted px-1 text-foreground">{uiT("取得先")}</span>}</span>
          <Level peak={device.peak} />
        </div>
      ))}
      {!devices.length && <p>{uiT("候補がありません")}</p>}
      <div className="border-t pt-1.5">
        {!devices.some(d => d.id === input?.id) &&
          <div className="break-words text-muted-foreground">{uiT("取得先")} {input?.name || uiT("未確認")}</div>}
        <div className="mt-1 flex flex-wrap items-center justify-between gap-1 font-medium">
          {uiT("実収音")}
          <span className={failed ? "text-destructive" : input?.state === "active" ? "text-emerald-600" : ""}>
            {failed ? uiT("取得失敗") : input?.state === "active" ? uiT("入力あり") :
              input?.state === "silent" ? uiT("無音") : uiT("未測定")}
          </span>
          {(input?.state === "active" || input?.state === "silent") && <Level peak={input.peak} />}
        </div>
      </div>
      {result.errors[source] && <p className="text-destructive">{result.errors[source]}</p>}
    </section>
  )
}

type LiveAudio = {
  targets?: Record<string, { name: string | null }>
  failures?: Record<string, string>
}

export function AudioCheckPanel({ check, busy, selection, select, live }: {
  check: (mode: AudioCheckMode, selection?: AudioSelection) => Promise<AudioCheck>
  busy?: AudioCheckMode | null
  selection: AudioSelection
  select: SelectAudio
  live?: LiveAudio
}) {
  const [result, setResult] = useState<AudioCheck>()
  const [error, setError] = useState("")
  const measure = async (mode: AudioCheckMode) => {
    setError("")
    try { setResult(await check(mode, selection)) }
    catch {
      setResult(undefined)
      setError(uiT("音源を確認できませんでした。機器の接続を確認してください。"))
    }
  }
  const change = async (source: AudioSource, id: string | null) => {
    setError("")
    try {
      await select(source, id)
      // 切り替えた側の前回の測定を無効にする。録音中の結果は会議の状態欄だけに出す。
      if (result && !live) {
        const inputs = { ...result.inputs }
        const errors = { ...result.errors }
        delete inputs[source]
        delete errors[source]
        delete errors.tone
        setResult({ ...result, inputs, errors })
      }
    } catch { setError(uiT("音源を変更できませんでした")) }
  }
  return (
    <details className="rounded-lg bg-muted/50 px-3 py-2 text-xs">
      <summary className="cursor-pointer font-medium">{live ? uiT("録音する機器を変更") : uiT("音源を確認")}</summary>
      <p className="my-2 text-muted-foreground">{uiT("選択はこの会議だけに適用されます。Windows の既定の機器は変更しません。")}</p>
      {!live && <p className="mb-2 text-muted-foreground">{uiT("確認中に話してください。音声は保存されません。テスト音は既定の出力先で短く鳴ります。")}</p>}
      <div className="flex flex-wrap gap-1.5">
        <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("devices")}>{result || live ? uiT("機器一覧を更新") : uiT("機器一覧")}</Button>
        {!live && <>
          <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("test")}>{uiT("発声を確認")}</Button>
          <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("tone")}><Volume2 />{uiT("テスト音を鳴らす")}</Button>
        </>}
      </div>
      <div aria-live="polite" className="mt-2 space-y-2">
        {busy && <p>{busy === "devices" ? uiT("機器を確認中…") : uiT("収音を確認中…")}</p>}
        {error && <p role="alert" className="text-destructive">{error}</p>}
        {(["onsite", "remote"] as const).map(source => {
          const devices = result?.devices.filter(d => d.source === source) ?? []
          const id = selection[source]
          const missing = id && !devices.some(d => d.id === id)
          const label = source === "onsite" ? uiT("マイク") : uiT("PC音声")
          return (
            <div key={source} className="space-y-1.5">
              <div className="flex items-center gap-2">
                <label className="flex min-w-0 flex-1 items-center gap-2">
                  <span className="w-12 shrink-0">{label}</span>
                  <select value={id ?? ""} disabled={!!busy} aria-label={label}
                    className="h-8 min-w-0 flex-1 rounded-md border bg-background px-2"
                    onChange={event => change(source, event.target.value || null)}>
                    <option value="">{uiT("自動")}</option>
                    {missing && <option value={id} disabled>{live?.targets?.[source]?.name || uiT("固定した機器")}</option>}
                    {devices.map(device => (
                      <option key={device.id} value={device.id}>{device.name}{device.default ? uiT("（既定）") : ""}</option>
                    ))}
                  </select>
                </label>
                {live?.failures?.[source] && <Button size="sm" variant="outline" disabled={!!busy}
                  onClick={() => change(source, id ?? null)}>{uiT("再試行")}</Button>}
              </div>
              {missing && result && <p className="text-destructive">{uiT("選択した機器が一覧にありません。接続を確認するか、自動に戻してください。")}</p>}
              {live && result?.errors[source] && <p className="text-destructive">{result.errors[source]}</p>}
              {!live && result && !busy && <SourceCheck result={result} source={source} />}
            </div>
          )
        })}
        {!live && result && !busy && <>
          {result.errors.tone && <p className="text-destructive">{result.errors.tone}</p>}
          <p className="text-muted-foreground">{uiT("機器の音量は確認開始時の値です。録音経路の最大音量は「実収音」で確認してください。")}</p>
        </>}
      </div>
    </details>
  )
}
