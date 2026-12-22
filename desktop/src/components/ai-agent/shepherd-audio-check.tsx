import { useState } from "react"
import { Mic, MonitorSpeaker, Volume2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { translate as uiT } from "@/lib/i18n"
import { peakLabel, type AudioCheck, type AudioCheckMode, type AudioSource } from "@/lib/shepherd-audio"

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

export function AudioCheckPanel({ check, busy }: {
  check: (mode: AudioCheckMode) => Promise<AudioCheck>
  busy?: AudioCheckMode | null
}) {
  const [result, setResult] = useState<AudioCheck>()
  const [failed, setFailed] = useState(false)
  const measure = async (mode: AudioCheckMode) => {
    setResult(undefined)
    setFailed(false)
    try { setResult(await check(mode)) }
    catch { setFailed(true) }
  }
  return (
    <details className="rounded-lg bg-muted/50 px-3 py-2 text-xs">
      <summary className="cursor-pointer font-medium">{uiT("音源を確認")}</summary>
      <p className="my-2 text-muted-foreground">{uiT("確認中に話してください。音声は保存されません。テスト音は既定の出力先で短く鳴ります。")}</p>
      <div className="flex flex-wrap gap-1.5">
        <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("devices")}>{uiT("機器一覧")}</Button>
        <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("test")}>{uiT("発声を確認")}</Button>
        <Button variant="outline" size="sm" disabled={!!busy} onClick={() => measure("tone")}><Volume2 />{uiT("テスト音を鳴らす")}</Button>
      </div>
      <div aria-live="polite" className="mt-2 space-y-2">
        {busy && <p>{busy === "devices" ? uiT("機器を確認中…") : uiT("収音を確認中…")}</p>}
        {failed && <p className="text-destructive">{uiT("音源を確認できませんでした。機器の接続を確認してください。")}</p>}
        {result && <>
          <SourceCheck result={result} source="onsite" />
          <SourceCheck result={result} source="remote" />
          {result.errors.tone && <p className="text-destructive">{result.errors.tone}</p>}
          <p className="text-muted-foreground">{uiT("機器の音量は確認開始時の値です。録音経路の最大音量は「実収音」で確認してください。")}</p>
        </>}
      </div>
    </details>
  )
}
