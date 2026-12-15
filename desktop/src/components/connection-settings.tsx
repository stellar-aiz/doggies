import { useEffect, useState } from "react"
import { Trash2 } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { REPO_ROOT } from "@/lib/repoRoot"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { getClaudeEndpoint, setClaudeEndpoint, type ClaudeEndpointKey } from "@/lib/user-settings"

// 社内の LLM ゲートウェイ経由でしか Claude を使えない利用者の入口（#242）。値の検査は Core の
// `settings set` が正本で、ここは断られた理由を欄の下に出すだけ。保存先は個人設定に限る。
type Field = { settingKey: ClaudeEndpointKey; label: string; placeholder: string; hint: string }

const FIELDS: Field[] = [
  {
    settingKey: "llm.claude_base_url",
    label: "Claude の接続先 URL",
    placeholder: "https://llm-gateway.example.com",
    hint: "空欄のときは Anthropic に直接つなぎます。入力すると、シークレット設定の Anthropic API Key をこの接続先へ送ります。",
  },
  {
    settingKey: "llm.claude_proxy",
    label: "Claude のプロキシ",
    placeholder: "http://proxy.example.com:8080",
    hint: "空欄のときは、この PC の環境変数の設定に従います。入力すると、Claude との通信にこのプロキシを使います。",
  },
]

export function ConnectionSettings() {
  useUiTranslation()
  return (
    <section aria-label={uiT("接続設定")} className="mt-4 border-b pb-4">
      <h3 className="font-semibold">{uiT("接続設定")}</h3>
      <p className="mt-2 mb-3 text-xs text-muted-foreground">{uiT("変更は次に開始する実行から反映されます。")}</p>
      <div className="space-y-3.5">
        {FIELDS.map(field => <EndpointField key={field.settingKey} {...field} />)}
      </div>
    </section>
  )
}

function EndpointField({ settingKey, label, placeholder, hint }: Field) {
  const [saved, setSaved] = useState<string | null>(null)
  const [value, setValue] = useState("")
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState<UiMessage | string | null>(null)

  useEffect(() => {
    let live = true
    getClaudeEndpoint(REPO_ROOT, settingKey)
      .then(current => { if (live) { setSaved(current); setValue(current ?? "") } })
      .catch((e: unknown) => { if (live) setError(errorUiMessage(e)) })
      .finally(() => { if (live) setBusy(false) })
    return () => { live = false }
  }, [settingKey])

  const save = async (next: string) => {
    setBusy(true)
    setError(null)
    try {
      await setClaudeEndpoint(REPO_ROOT, settingKey, next)
      setSaved(next || null)
      setValue(next)
    } catch (e) {
      setError(errorUiMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const draft = value.trim()
  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-2">
        <Label htmlFor={settingKey}>{uiT(label)}</Label>
        {saved && <Badge variant="secondary">{uiT("設定済み")}</Badge>}
      </div>
      <div className="flex gap-2">
        <Input id={settingKey} value={value} placeholder={placeholder} disabled={busy}
          autoComplete="off" spellCheck={false} aria-invalid={error ? true : undefined}
          onChange={e => { setValue(e.target.value); setError(null) }} />
        <Button onClick={() => void save(draft)} disabled={busy || !draft || draft === saved}>{uiT("保存")}</Button>
        {saved && (
          <Button variant="outline" size="icon" onClick={() => void save("")} disabled={busy} title={uiT("削除")}>
            <Trash2 className="h-4 w-4" />
          </Button>
        )}
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{renderUiMessage(error)}</p>}
      <p className="text-xs text-muted-foreground">{uiT(hint)}</p>
    </div>
  )
}
