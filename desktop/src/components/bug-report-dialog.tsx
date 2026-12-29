import { useState } from "react"
import { Bug, FolderOpen, Mail } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { translate as uiT } from "@/lib/i18n"
import { openReportMail, prepareReport, validRecipient, type Report } from "@/lib/bug-report"
import { openInFileManager } from "@/lib/reveal"

export function BugReportDialog({ project }: { project: { name: string; path: string } }) {
  useUiTranslation()
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={uiT("不具合を報告")} title={uiT("不具合を報告")}><Bug /></Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-xl">
        <ReportForm project={project} />
      </DialogContent>
    </Dialog>
  )
}

function ReportForm({ project }: { project: { name: string; path: string } }) {
  const [address, setAddress] = useState("")
  const [body, setBody] = useState("")
  const [report, setReport] = useState<Report>()
  const [selected, setSelected] = useState("")
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState("")
  const subject = uiT("Doggies の不具合報告")
  const data = report?.diagnostics
  const path = report?.path

  async function prepare(run = selected) {
    const digest = run === selected ? report?.digest : undefined
    setBusy(true)
    setNotice("")
    try {
      const next = await prepareReport(project.path, digest, run)
      setSelected(run)
      if (digest && !next.path) setNotice(uiT("記録が更新されました。新しい内容を確認してください。"))
      setReport(next)
    } catch {
      setReport(undefined)
      setSelected("")
      if (run) {
        setNotice(uiT("選択した実行を確認できません。送付内容を確認し、選び直してください。"))
        return
      }
      setNotice(uiT("診断情報を準備できませんでした。再試行するか、説明だけでメールを作成できます。"))
    } finally {
      setBusy(false)
    }
  }

  async function compose() {
    setBusy(true)
    try {
      await openReportMail(address, subject, body)
      setNotice(uiT("メール画面で宛先と添付内容を確認してから送信してください。"))
    } catch {
      setNotice(uiT("メールアプリを開けませんでした。再試行するか、宛先・件名・説明を手動でコピーしてください。"))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{uiT("不具合を報告")}</DialogTitle>
        <DialogDescription>{uiT("対象案件（名前は送信しません）")} · {project.name}</DialogDescription>
      </DialogHeader>
      <label className="grid gap-1.5 text-sm font-medium">
        {uiT("開発者のメールアドレス")}
        <Input type="email" value={address} placeholder="support@example.com" onChange={e => setAddress(e.target.value)} />
      </label>
      <p className="text-sm"><span className="mr-3 text-muted-foreground">{uiT("件名")}</span>{subject}</p>
      <label className="grid gap-1.5 text-sm font-medium">
        {uiT("説明")}
        <textarea className="min-h-24 rounded-md border bg-background p-3 text-sm font-normal"
          placeholder={uiT("どの操作で何が起きましたか？ 個人情報や機密は書かないでください。")}
          value={body} onChange={e => setBody(e.target.value)} />
      </label>
      <div className="grid gap-2 rounded-lg border bg-muted/40 p-3 text-sm">
        <strong>{uiT("添付する診断情報")}</strong>
        <p className="text-xs text-muted-foreground">{uiT("この端末の環境と各犬の実行を最大3件ずつ確認できます。会話・資料・生ログは含みません。")}</p>
        {data && <>
          {!!report?.options?.length && <label className="grid gap-1">
            {uiT("優先する実行（各犬3件まで）")}
            <select className="w-full rounded border bg-background p-2" disabled={busy}
              value={selected} onChange={e => void prepare(e.target.value)}>
              <option value="">{uiT("自動（各犬の直近3件）")}</option>
              {report.options.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}
            </select>
          </label>}
          <div>Doggies {data.version} · {data.os} · Python {data.python}</div>
          {data.runs.length === 0 && <p>{uiT("実行記録がありません。環境情報のみ添付できます。")}</p>}
          {!data.runs.some(r => r.trace_frames?.length) && <p>{uiT("提供できるスタックトレースはありません。")}</p>}
          <details>
            <summary className="cursor-pointer underline underline-offset-4">{uiT("ZIP の全項目を表示")}</summary>
            <pre className="mt-2 max-h-44 overflow-auto rounded border bg-background p-2 text-xs">{JSON.stringify(data, null, 2)}</pre>
          </details>
        </>}
        {path && <>
          <p>{uiT("メールに次の ZIP を手動で添付してください。自動送信はしません。")}</p>
          <code className="select-all break-all text-xs">{path}</code>
          <Button variant="outline" size="sm" onClick={() => void openInFileManager(path).catch(() =>
            setNotice(uiT("フォルダを開けませんでした。表示されたパスから ZIP を選んでください。")))}>
            <FolderOpen />{uiT("ZIP の場所を開く")}
          </Button>
        </>}
      </div>
      {notice && <p role="status" className="text-sm">{notice}</p>}
      <DialogFooter className="flex-wrap">
        <DialogClose asChild><Button variant="outline">{uiT("キャンセル")}</Button></DialogClose>
        {!path && <Button disabled={busy} onClick={() => void prepare()}>
          {busy ? uiT("準備中…") : report ? uiT("確認した内容で ZIP を作成") : uiT("送付内容を確認")}
        </Button>}
        {(path || notice) && <Button disabled={busy || !validRecipient(address) || !body.trim()} onClick={compose}>
          <Mail />{path ? uiT("メールを作成") : uiT("説明だけでメールを作成")}
        </Button>}
      </DialogFooter>
    </>
  )
}
