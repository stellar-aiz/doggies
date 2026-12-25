import { useState } from "react"
import { Download, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { translate as uiT } from "@/lib/i18n"
import { speechModels, type SpeechCandidate, type SpeechInventory } from "@/lib/speech-models"

const size = (bytes: number) => (bytes / 1048576).toFixed(1) + " MiB"

export function SpeechModels({ reload }: { reload: () => void }) {
  const [inventory, setInventory] = useState<SpeechInventory>()
  const [source, setSource] = useState("")
  const [candidates, setCandidates] = useState<SpeechCandidate[]>([])
  const [notice, setNotice] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [remove, setRemove] = useState("")
  const [token, setToken] = useState("")
  const [percent, setPercent] = useState(0)
  const languages = { ja: uiT("日本語"), en: uiT("英語") }
  const label = (codes: string[]) => codes.map(code => languages[code as keyof typeof languages]).join(" / ")

  async function perform(task: () => Promise<SpeechInventory | void>) {
    setNotice(false)
    setBusy(true)
    setError("")
    setRemove("")
    try {
      const result = await task()
      if (result) {
        setInventory(result)
        reload()
      }
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e))
    } finally {
      setBusy(false)
      setToken("")
    }
  }

  function install({ id, repo, revision }: SpeechCandidate) {
    const token = crypto.randomUUID().replaceAll("-", "")
    setToken(token)
    setPercent(0)
    void perform(async () => {
      const result = await speechModels("install", { id, repo, revision, token }, setPercent)
      setCandidates([])
      setNotice(true)
      return result
    })
  }

  return <details className="mt-4 border-t pt-3 text-sm" onToggle={event => {
    if (event.currentTarget.open && !busy) void perform(() => speechModels("list"))
  }}>
    <summary className="cursor-pointer font-medium">{uiT("高度な設定")} · {uiT("音声認識モデル")}</summary>
    <div className="mt-3 grid min-w-0 gap-4">
      {inventory && <>
        <div className="space-y-2">
          {Object.entries(languages).map(([language, name]) => {
            const current = inventory.selected[language] || ""
            return <label key={language} className="flex items-center gap-3">
              <span className="w-14 shrink-0">{name}</span>
              <select className="min-w-0 flex-1 rounded-md border bg-background p-2" disabled={busy} value={current}
                onChange={event => void perform(() => speechModels("choose", { language, id: event.target.value }))}>
                <option value="">{current ? uiT("標準に戻す") : uiT("標準を使う")}</option>
                {inventory.rows.filter(row => row.kind === "added" && row.languages.includes(language)).map(row =>
                  <option key={row.id} value={row.id} disabled={!row.ready}>{row.repo} {row.prefix} · {row.revision.slice(0,8)}</option>)}
              </select>
            </label>
          })}
          <p className="text-xs text-muted-foreground">{uiT("変更は次の録音から適用されます。標準に戻しても追加モデルは残ります。")}</p>
        </div>
        <section className="space-y-2">
          <h4 className="font-medium">{uiT("モデルを追加")}</h4>
          <p className="text-xs text-muted-foreground">{uiT("公開 Hugging Face の Haas / Parakeet（INT8）に対応。信頼できる配布元を指定してください。")}</p>
          <form className="flex gap-2" onSubmit={event => {
            event.preventDefault()
            if (busy || !source.trim()) return
            void perform(async () => {
              const result = await speechModels<{ candidates: SpeechCandidate[] }>("inspect", { source })
              setCandidates(result.candidates)
            })
          }}>
            <Input disabled={busy} aria-label={uiT("モデルの URL または ID")} placeholder={uiT("配布元/モデル名 または URL")} value={source}
              onChange={event => { setSource(event.target.value); setCandidates([]); setError("") }} />
            <Button size="sm" variant="outline" disabled={busy || !source.trim()}>{uiT("確認")}</Button>
          </form>
          {candidates.map(item => <div className="space-y-2 rounded-md bg-muted p-3" key={item.id}>
            <p className="break-all font-medium">{item.repo} {item.prefix} · {item.revision.slice(0,8)}</p>
            <p className="text-xs">{item.loader} INT8 · {label(item.languages)} · {size(item.size)} · {uiT("取得元のライセンス")} {item.license}</p>
            <p className="text-xs text-muted-foreground">{uiT("言語は配布元の申告です。取得後にファイルの照合と動作確認を行います。")}</p>
            <Button size="sm" disabled={busy || inventory.rows.some(row => row.id === item.id && row.ready)}
              onClick={() => install(item)}><Download />{inventory.rows.some(row => row.id === item.id && row.ready) ? uiT("導入済み") : uiT("ダウンロード")}</Button>
          </div>)}
        </section>
      </>}
      {busy && <div role="status" className="flex items-center gap-2">
        {token ? <>
          <progress className="min-w-0 flex-1" value={percent} max={100} />
          {percent === 100 ? uiT("検証中…") : percent + "%"}
          <Button size="sm" variant="outline" onClick={() => void speechModels("cancel", { token })
            .catch(e => setError(String(e)))}>{uiT("中止")}</Button>
        </> : uiT("確認中…")}
      </div>}
      {notice && <p role="status">{uiT("取得しました。使用する言語を上で選択してください。")}</p>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      {inventory && <section>
        <h4 className="font-medium">{uiT("端末のモデル")}</h4>
        <ul className="divide-y">
          {inventory.rows.map(row => {
            const selected = Object.entries(inventory.selected).filter(([,id]) => id === row.id).map(([lang]) => lang)
            const old = row.kind === "old"
            return <li className="space-y-1 py-3" key={row.id}>
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0 space-y-1">
                  <p className="break-all font-medium">{row.repo} {row.prefix}</p>
                  <p className="text-xs text-muted-foreground">{old ? uiT("旧標準") : row.kind === "standard" ? uiT("標準") : uiT("追加")}
                    {" · "}{row.revision.slice(0,8)} · {size(row.size)} {label(row.languages)}
                    {!old && (row.ready ? " · " + uiT("使用可能") : " · " + uiT("未導入または破損"))}</p>
                  {row.kind === "standard" && row.ready && row.languages.some(lang => !inventory.selected[lang]) &&
                    <p className="text-xs">{uiT("標準を使用中")}</p>}
                  {selected.length > 0 && <p className="text-xs">{label(selected)} · {uiT("選択中。削除するには標準に戻してください。")}</p>}
                </div>
                {row.kind !== "standard" && !selected.length && remove !== row.id &&
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => setRemove(row.id)}><Trash2 />{uiT("削除")}</Button>}
              </div>
              {row.kind === "added" && !row.ready && <Button variant="outline" size="sm" disabled={busy}
                onClick={() => install(row)}>{uiT("同じ版を再取得")}</Button>}
              {remove === row.id && <div className="space-y-2 rounded-md border p-3">
                <p>{uiT("このモデルを削除しますか？ 選択中の言語はありません。解放見込み {{size}}", { size: size(row.size) })}</p>
                <div className="flex gap-2">
                  <Button size="sm" variant="outline" onClick={() => setRemove("")}>{uiT("キャンセル")}</Button>
                  <Button size="sm" variant="destructive" onClick={() => void perform(() =>
                    speechModels("remove", { id: row.id, confirm: row.id }))}>{uiT("削除する")}</Button>
                </div>
              </div>}
            </li>
          })}
        </ul>
      </section>}
    </div>
  </details>
}
