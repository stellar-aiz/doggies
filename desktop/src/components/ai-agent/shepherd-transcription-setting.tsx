import { useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { translate as uiT } from "@/lib/i18n"
import {
  getDelayedTranscription, setDelayedTranscription, type DelayedTranscriptionSetting,
} from "@/lib/user-settings"

/** この端末の録音設定だけを扱う。認識処理の寿命は既存のlisten側に任せる。 */
export function ShepherdTranscriptionSetting({ repoRoot, onBusyChange }: {
  repoRoot: string; onBusyChange: (busy: boolean) => void
}) {
  const [setting, setSetting] = useState<DelayedTranscriptionSetting | null>(null)
  const [draft, setDraft] = useState("")
  const [error, setError] = useState(false)
  const [saving, setSaving] = useState(false)
  const busy = useRef(false)

  useEffect(() => {
    let active = true
    getDelayedTranscription(repoRoot).then(value => {
      if (active) { setSetting(value); setDraft(String(value.minutes)); setError(false) }
    }).catch(() => { if (active) setError(true) })
    return () => { active = false }
  }, [repoRoot])

  const save = async (minutes: number) => {
    if (!setting || busy.current) return
    busy.current = true
    setSaving(true)
    onBusyChange(true)
    setError(false)
    try {
      await setDelayedTranscription(repoRoot, minutes)
      setSetting({ ...setting, minutes })
      setDraft(String(minutes))
    } catch { setError(true) }
    finally { busy.current = false; setSaving(false); onBusyChange(false) }
  }
  const value = /^\d+$/.test(draft) ? Number(draft) : NaN
  const valid = setting && Number.isInteger(value) && value >= 1 && value <= setting.maxMinutes
  const summary = setting
    ? setting.minutes > 0 ? uiT("{{minutes}}分遅れで文字起こし", { minutes: setting.minutes }) : uiT("会議後に文字起こし")
    : error ? uiT("設定を読み取れませんでした") : uiT("設定を読み込み中")

  return (
    <details className="rounded-lg border border-border px-3 py-2 text-sm">
      <summary className="cursor-pointer text-muted-foreground">{uiT("詳細設定")} · {summary}</summary>
      <div className="mt-3 flex flex-col gap-3">
        <label className="flex items-center gap-2">
          <Checkbox checked={!!setting?.minutes} disabled={!setting || saving}
            onCheckedChange={checked => { if (setting) void save(checked ? setting.defaultOnMinutes : 0) }} />
          {uiT("会議中に遅延文字起こしする")}
        </label>
        <p className="text-xs text-muted-foreground">{uiT("この端末のローカル録音に適用します。変更は次回の録音から反映されます。")}</p>
        <p className="text-xs text-muted-foreground">{uiT("会議URLでの参加には適用されません。会議中に文字起こし本文は表示しません。")}</p>
        {!!setting?.minutes && (
          <div className="flex items-center gap-2">
            <label htmlFor="shepherd-delay-minutes">{uiT("遅延（分）")}</label>
            <Input id="shepherd-delay-minutes" type="number" min={1} max={setting.maxMinutes} step={1}
              value={draft} onChange={e => setDraft(e.target.value)} disabled={saving} className="w-20" />
            <Button size="sm" variant="outline" disabled={saving || !valid || value === setting.minutes}
              onClick={() => void save(value)}>{uiT("保存")}</Button>
            {!valid && <span role="alert" className="text-xs text-destructive">
              {uiT("1〜{{max}}の整数を入力してください", { max: setting.maxMinutes })}
            </span>}
          </div>
        )}
        {saving && <p role="status" className="text-xs">{uiT("設定を保存中")}</p>}
        {error && <p role="alert" className="text-xs text-destructive">
          {setting ? uiT("設定を保存できませんでした。保存前の値を維持しています。") : uiT("設定を読み取れませんでした")}
        </p>}
      </div>
    </details>
  )
}
