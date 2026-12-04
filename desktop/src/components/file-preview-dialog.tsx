import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useMemo, useRef, useState } from "react"
import { Loader2 } from "lucide-react"
import { Dialog, DialogContent } from "@/components/ui/dialog"
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { ImagePreviewDialog } from "@/components/project-image"
import { FilePreviewHeader } from "@/components/file-preview-frame"
import { appendAppLog } from "@/lib/app-log"
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from "@/components/ui/accordion"
import { decodeText, ENCODINGS, FILE_PREVIEW_SIZE, fileFailureMessage, focusDialogWindow, onNavigationBlocked, openWithDefaultApp, readProjectPdf, removedLabels, type Encoding, type PdfView } from "@/lib/file-preview"
import { fileFailure, readProjectPreview } from "@/lib/project-files"
import { fileKindOf, type FileView } from "@/lib/project-paths"
import { cn } from "@/lib/utils"

// ファイルをクリックしたときの共通の画面（#3140）。種類ごとの動きの表（lib/project-paths.ts の
// FILE_KINDS）を見て、中身の欄に .md・画像・テキスト・PDF・案内のどれかを入れる。.md と画像は
// 今の画面（#1410・#2962）をそのまま使い、上部だけを共通の外枠にそろえる。
//
// テキスト・PDF・案内の画面は applog に `[file-preview]` で開いた・閉じた・読めなかった（理由）を残す
// （.md の `[md-preview]`・画像の `[img-preview]` は既存のテストが固定しているので変えない）。

function record(message: string): void {
  try {
    void appendAppLog(message).catch((logError) => {
      console.error("[file-preview] failed to append app log", logError)
    })
  } catch (logError) {
    console.error("[file-preview] failed to append app log", logError)
  }
}

/** 共通の画面を開く。表にない拡張子は何も描かない（呼び出し側はそもそも開かない）。 */
export function FilePreviewDialog({ projectDir, relPath, onOpenChange, from }: {
  projectDir: string
  /** プロジェクトルート相対パス。見出しにもそのまま使う。 */
  relPath: string
  onOpenChange: (open: boolean) => void
  /** どこから開いたか（記録用。tree / path-link）。 */
  from: string
}) {
  const kind = fileKindOf(relPath)
  if (!kind) return null
  const actions = { projectDir, relPath, from }
  if (kind.view === "markdown") {
    return <MarkdownPreviewDialog projectDir={projectDir} relPath={relPath} open onOpenChange={onOpenChange} actions={actions} />
  }
  if (kind.view === "image") {
    return <ImagePreviewDialog projectDir={projectDir} relPath={relPath} onOpenChange={onOpenChange} actions={actions} />
  }
  return <OtherPreviewDialog view={kind.view} actions={actions} onOpenChange={onOpenChange} />
}

function OtherPreviewDialog({ view, actions, onOpenChange }: {
  view: Exclude<FileView, "markdown" | "image">
  actions: { projectDir: string; relPath: string; from: string }
  onOpenChange: (open: boolean) => void
}) {
  useUiTranslation()
  const { projectDir, relPath, from } = actions
  useEffect(() => record(`[file-preview] opened: ${relPath} view=${view} (from: ${from})`), [relPath, view, from])

  const handleOpenChange = (next: boolean) => {
    if (!next) record(`[file-preview] closed by user: ${relPath}`)
    onOpenChange(next)
  }

  return (
    <Dialog open onOpenChange={handleOpenChange}>
      <DialogContent showCloseButton={false} className={cn("flex flex-col", FILE_PREVIEW_SIZE, view === "pdf" ? "h-[88vh]" : "max-h-[88vh]")}
        onOpenAutoFocus={focusDialogWindow}>
        <FilePreviewHeader heading={relPath} actions={actions} />
        {view === "notice" ? (
          <p className="text-sm text-muted-foreground">
            {uiT("この種類のファイルは、アプリの中では表示しません。「既定のアプリで開く」か「フォルダを開く」から開いてください。")}</p>
        ) : (
          <PreviewBody view={view} projectDir={projectDir} relPath={relPath} />
        )}
      </DialogContent>
    </Dialog>
  )
}

type Loaded<T> =
  | { status: "loading" }
  | { status: "ready"; value: T }
  | { status: "error"; kind: string }

/** 主体（projectDir + relPath）ごとに 1 回読む。主体が変わったら前の結果を使わない。`dispose` は結果を捨てるときに呼ぶ。 */
function useLoad<T>(projectDir: string, relPath: string, load: () => Promise<T>, dispose?: (value: T) => void): Loaded<T> {
  const key = `${projectDir}::${relPath}`
  const [state, setState] = useState<{ key: string; loaded: Loaded<T> } | null>(null)
  const loadRef = useRef(load)
  const disposeRef = useRef(dispose)
  useEffect(() => {
    loadRef.current = load
    disposeRef.current = dispose
  })
  useEffect(() => {
    let cancelled = false
    let held: T | null = null
    loadRef.current()
      .then((value) => {
        if (cancelled) return disposeRef.current?.(value)
        held = value
        setState({ key, loaded: { status: "ready", value } })
      })
      .catch((error: unknown) => {
        if (cancelled) return
        const kind = fileFailure(error).kind
        record(`[file-preview] failed: ${relPath} kind=${kind}`)
        setState({ key, loaded: { status: "error", kind } })
      })
    return () => {
      cancelled = true
      if (held !== null) disposeRef.current?.(held)
    }
  }, [key, relPath])
  return state?.key === key ? state.loaded : { status: "loading" }
}

function Loading() {
  useUiTranslation()
  return (
    <span className="flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 className="size-4 shrink-0 animate-spin" />
      {uiT("読み込んでいます…")}</span>
  )
}

function PreviewBody({ view, projectDir, relPath }: { view: "text" | "pdf"; projectDir: string; relPath: string }) {
  return view === "pdf"
    ? <PdfPreview projectDir={projectDir} relPath={relPath} />
    : <TextPreview projectDir={projectDir} relPath={relPath} />
}

function TextPreview({ projectDir, relPath }: { projectDir: string; relPath: string }) {
  const loaded = useLoad(projectDir, relPath, () => readProjectPreview(projectDir, relPath))
  if (loaded.status === "loading") return <Loading />
  if (loaded.status === "error") return <p className="text-sm text-muted-foreground">{fileFailureMessage(loaded.kind)}</p>
  return <TextView bytes={loaded.value} relPath={relPath} />
}

type PdfLoaded = { pdf: PdfView; url: string }

/**
 * PDF は、無害化のレイヤー（native の `pdf_guard.rs`）が決めた見せ方に従って描き分けるだけで、中身は判断しない（#3337）。
 * Blob URL は型を application/pdf に固定する（中身が HTML のファイルを HTML として描かせない）。
 */
function PdfPreview({ projectDir, relPath }: { projectDir: string; relPath: string }) {
  useUiTranslation()
  const loaded = useLoad<PdfLoaded>(projectDir, relPath, async () => {
    const { pdf, bytes } = await readProjectPdf(projectDir, relPath)
    return { pdf, url: URL.createObjectURL(new Blob([bytes], { type: "application/pdf" })) }
  }, (value) => URL.revokeObjectURL(value.url))
  const [consented, setConsented] = useState(false)
  const [openError, setOpenError] = useState<string | null>(null)
  const pdf = loaded.status === "ready" ? loaded.value.pdf : null

  useEffect(() => {
    if (!pdf) return
    const found = "found" in pdf ? Object.entries(pdf.found).map(([name, count]) => `${name}:${count}`).join(",") : ""
    record(`[file-preview] pdf view=${pdf.view}${"reason" in pdf ? ` reason=${pdf.reason}` : ""}${found ? ` found=${found}` : ""}: ${relPath}`)
  }, [pdf, relPath])

  if (loaded.status === "loading") return <Loading />
  if (loaded.status === "error") return <p className="text-sm text-muted-foreground">{fileFailureMessage(loaded.kind)}</p>
  const { url } = loaded.value
  const openApp = async () => setOpenError(await openWithDefaultApp(projectDir, relPath, "pdf-consent"))

  // 中身が PDF でないものは PDF ビューアに渡さない。ビューアの「開くことができません」と「最新の情報に更新」は
  // doggies の画面ごと読み直し、doggies が悪いように見えるため（#3337）。
  if (pdf?.view === "not_pdf") {
    return (
      <div role="alert" className="flex flex-col gap-2 rounded border border-border bg-muted/40 p-4 text-sm">
        <p className="font-semibold">{uiT("このファイルは PDF として読めません。")}</p>
        <p className="text-muted-foreground">{uiT("拡張子は .pdf ですが、中身が PDF ではないか、壊れています。中身を確かめるなら「フォルダを開く」から開いてください。")}</p>
      </div>
    )
  }

  if (pdf?.view === "needs_consent" && !consented) {
    return (
      <div role="alertdialog" aria-labelledby="pdf-consent-title" className="flex flex-col gap-3 rounded border border-border bg-muted/40 p-4 text-sm">
        <p id="pdf-consent-title" className="font-semibold">{uiT("この PDF には、スクリプトなどの動くものが含まれている可能性があり、取り除けませんでした。")}</p>
        <p className="text-muted-foreground">{uiT("表示すると、PDF の中のスクリプトが動くことがあります。表示しますか？")}</p>
        {openError && <p role="alert" className="text-destructive">{openError}</p>}
        <div className="flex gap-2">
          <Button variant="outline" onClick={() => { record(`[file-preview] pdf shown without sanitizing by user: ${relPath}`); setConsented(true) }}>{uiT("表示する")}</Button>
          <Button variant="outline" onClick={() => void openApp()}>{uiT("既定のアプリで開く")}</Button>
        </div>
      </div>
    )
  }
  return (
    <>
      {pdf?.view === "sanitized" && (
        // 元の PDF と違うものを見ていることを、見落とされない形で伝える（内容が違うという誤解を防ぐ）。
        // PDF の表示域を取りすぎないよう、1 行目だけを見出しにしたアコーディオンにし、詳しくは開いたときに出す。
        <div role="status" className="shrink-0 text-destructive">
          <Accordion type="single" collapsible>
            <AccordionItem value="sanitized" className="border-b-0">
              <AccordionTrigger className="py-2">
                <span className="font-semibold">
                  {uiT("この表示は元の PDF と同じではありません（安全のため、動くものを取り除いています）")}</span>
              </AccordionTrigger>
              <AccordionContent className="pb-3">
                <p>{uiT("取り除いたもの：{{value0}}", { value0: removedLabels(pdf.found).join("・") })}</p>
                <p className="mt-1">{uiT("リンク・コメント・入力欄は表示されません。元の PDF は「既定のアプリで開く」で見られます。")}</p>
                {openError && <p role="alert" className="mt-1">{openError}</p>}
                <Button variant="outline" size="sm" className="mt-2" onClick={() => void openApp()}>{uiT("元の PDF を既定のアプリで開く")}</Button>
              </AccordionContent>
            </AccordionItem>
          </Accordion>
        </div>
      )}
      {pdf?.view === "needs_consent" && (
        <p role="status" className="shrink-0 text-xs text-destructive">
          {uiT("動くものを取り除けなかった PDF を、そのまま表示しています。")}</p>
      )}
      <PdfFrame url={url} projectDir={projectDir} relPath={relPath} />
    </>
  )
}

function TextView({ bytes, relPath }: { bytes: ArrayBuffer; relPath: string }) {
  useUiTranslation()
  // 既定は UTF-8。読めなければ Shift_JIS に切り替え、その旨を出す。
  const initial = useMemo(() => (decodeText(bytes, "utf-8") === null ? "shift_jis" : "utf-8"), [bytes])
  const [chosen, setChosen] = useState<Encoding | null>(null)
  const encoding = chosen ?? initial
  const text = useMemo(() => decodeText(bytes, encoding), [bytes, encoding])

  useEffect(() => {
    if (initial === "shift_jis") record(`[file-preview] not utf-8, shown as shift_jis: ${relPath}`)
  }, [initial, relPath])

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
        <label className="flex items-center gap-1">
          {uiT("文字コード")}
          <select value={encoding} onChange={(event) => setChosen(event.target.value as Encoding)}
            className="rounded border border-border bg-background px-1 py-0.5 text-foreground">
            {ENCODINGS.map((e) => <option key={e.value} value={e.value}>{e.label}</option>)}
          </select>
        </label>
        {chosen === null && initial === "shift_jis" && <span>{uiT("UTF-8 として読めなかったため、Shift_JIS で表示しています。")}</span>}
      </div>
      {text === null ? (
        <p className="text-sm text-muted-foreground">{uiT("この文字コードでは読めません。別の文字コードを選んでください。")}</p>
      ) : (
        <pre className="min-h-0 flex-1 overflow-auto rounded border border-border bg-muted/40 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-all">{text}</pre>
      )}
    </div>
  )
}

/**
 * WebView の標準の PDF 表示（Windows は WebView2、mac は WKWebView）。PDF の中のリンクを押すと doggies の
 * ウィンドウごとそのページへ移ってしまうので、Rust 側（navigation_guard）が止める。止めたら、doggies の中からは
 * PDF のリンクを開けないことと、既定のアプリで PDF を開いてそこからリンクを開くことを案内する。
 */
function PdfFrame({ url, projectDir, relPath }: { url: string; projectDir: string; relPath: string }) {
  useUiTranslation()
  const [linkBlocked, setLinkBlocked] = useState(false)
  const [openError, setOpenError] = useState<string | null>(null)

  useEffect(() => {
    let stop: (() => void) | null = null
    let cancelled = false
    onNavigationBlocked(() => {
      record(`[file-preview] link blocked: ${relPath}`)
      setOpenError(null)
      setLinkBlocked(true)
    }).then((unlisten) => {
      if (cancelled) unlisten()
      else stop = unlisten
    }).catch((error: unknown) => {
      record(`[file-preview] link guard listen failed: ${relPath} error=${error instanceof Error ? error.message : String(error)}`)
    })
    return () => {
      cancelled = true
      stop?.()
    }
  }, [relPath])

  const openApp = async () => {
    const error = await openWithDefaultApp(projectDir, relPath, "pdf-link")
    setOpenError(error)
    if (!error) setLinkBlocked(false)
  }

  return (
    <>
      <iframe src={url} title={relPath} className="min-h-0 w-full flex-1 rounded border-0" />
      <AlertDialog open={linkBlocked} onOpenChange={setLinkBlocked}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{uiT("PDF の中のリンクは開けません")}</AlertDialogTitle>
            <AlertDialogDescription>
              {uiT("doggies の中からは、PDF の中のリンクを開けません。「既定のアプリで開く」で PDF を開き、そこからリンクを開いてください。")}</AlertDialogDescription>
          </AlertDialogHeader>
          {openError && <p role="alert" className="text-sm text-destructive">{openError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel>{uiT("閉じる")}</AlertDialogCancel>
            <Button onClick={() => void openApp()}>{uiT("既定のアプリで開く")}</Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  )
}
