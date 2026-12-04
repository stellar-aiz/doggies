import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEscapeImeGuard } from "@/hooks/use-stop-on-escape"
import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react"
import { Loader2 } from "lucide-react"
import { Dialog, DialogContent } from "@/components/ui/dialog"
import { FilePreviewHeader } from "@/components/file-preview-frame"
import { FILE_PREVIEW_SIZE, focusDialogWindow } from "@/lib/file-preview"
import { MarkdownDoc } from "@/components/ai-agent/markdown-doc"
import { useProjectFile, type ProjectFile } from "@/hooks/use-project-file"
import { useOptionalWorkspaceFocus } from "@/hooks/useWorkspaceFocus"
import { appendAppLog, recordAppDiagnostic } from "@/lib/app-log"
import { cn } from "@/lib/utils"
import { DIALOG_ASIDE, DIALOG_ASIDE_STORAGE_KEY, dialogAsideMaximum, parseDialogAsideWidth, serializeDialogAsideWidth } from "@/lib/pane-layout"
import { ResizeHandle } from "@/components/ui/pane-resize-handle"
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog"

// プロジェクトツリーから .md を読むための全画面プレビュー（#1410）。
// 要件定義書は 80〜110 行あり、枠内ビューでは読みにくいので全画面ダイアログへ逃がす
// 犬に依存しない部品としてここに置く。
//
// #1466 で閲覧専用をやめ、MarkdownDoc に載せ替えて編集・保存できるようにした（「表示できる
// .md は編集・保存もできる」を全経路で成立させるため）。shepherd correct（#1277）との
// 二重化を理由に read-only にしていたが、手編集も対話更新も同じ実ファイルへ収束するので
// 経路が 2 つあること自体は矛盾しない。
//
// 本文の所有者は useProjectFile（#1918 → #1919 で移送）。relPath が変わればディスクを
// 読み直すので、呼び出し側の条件マウントに依存せず本文が追随する。

// 表示・終了を applog に残す（#2027）。#2027 では返答文サブツリーの remount でプレビューが
// 無言で消えていたが、ログには開いたことすら残っておらず、doctor はログだけでは「閉じた」と
// すら言えなかった。終了を 1 語彙に丸めず、**ユーザーの操作（× / Esc / 外側クリック）**と
// **アンマウントによる消滅**を書き分ける。前者は正常、後者は #2027 型の不具合の徴候である。
//
// 呼び出し側 2 経路（project-tree.tsx / project-path-link.tsx）はどちらもダイアログを条件
// マウントするので、ここ 1 か所で両方の導線を覆える。
function record(message: string): void {
  // 診断のための配管であって機能ではないので、書き込み失敗でプレビューを落とさない。
  try {
    void appendAppLog(message).catch((logError) => {
      console.error("[md-preview] failed to append app log", logError)
    })
  } catch (logError) {
    console.error("[md-preview] failed to append app log", logError)
  }
}

export function MarkdownPreviewDialog({
  projectDir,
  relPath,
  open,
  onOpenChange,
  readOnly = false,
  missingAsEmpty = false,
  reloadKey,
  content,
  source,
  footer,
  aside,
  onEscapeKeyDown,
  file: ownedFile,
  title,
  loadErrorMessage,
  missingMessage,
  actions,
  onSaved,
}: {
  projectDir?: string
  /** プロジェクトルート相対パス。ヘッダの見出しにもそのまま使う（どの階層の .md か判る）。 */
  relPath: string
  open: boolean
  onOpenChange: (open: boolean) => void
  readOnly?: boolean
  missingAsEmpty?: boolean
  reloadKey?: unknown
  /** 保存先がない本文は読み取り専用で表示する。 */
  content?: string
  source?: string
  /** 呼び出し元固有の操作。本文とは別のスクロール領域に置く。 */
  footer?: ReactNode
  /** 本文の横に並べる呼び出し元固有の欄（議事録の修正チャット。#3106）。狭いダイアログでは本文の下に積む。 */
  aside?: ReactNode
  /** 呼び出し元が Escape を消費する場合だけ指定する。既定は従来の閉じる操作。 */
  onEscapeKeyDown?: (event: KeyboardEvent) => void
  /** 本文の所有者を呼び出し元が持つとき（共有メモリ。#3079）。省けば relPath のファイルを読み書きする。 */
  file?: ProjectFile
  /** 見出し。省けば relPath。パスを見せたくない本文に使う。 */
  title?: string
  loadErrorMessage?: string
  missingMessage?: string
  /**
   * 共通の画面の「既定のアプリで開く」「フォルダを開く」を出す（#3140）。ツリー・返答文のパスのリンクから
   * 開くときだけ渡す。ほかの呼び出し口（ドーベルマンのペインなど）の動きは変えない。
   */
  actions?: { projectDir: string; relPath: string; from: string }
  /** 保存が完了するたびに呼ぶ（ホームの基本文脈の字数を取り直す。#3677）。 */
  onSaved?: () => void
}) {
  useUiTranslation()
  const projectFile = useProjectFile(projectDir, content === undefined && !ownedFile ? relPath : undefined, reloadKey)
  const file = ownedFile ?? projectFile
  const heading = title ?? relPath
  const workspace = useOptionalWorkspaceFocus()
  const registerLeaveGuard = workspace?.registerLeaveGuard
  const [confirmDiscard, setConfirmDiscard] = useState(false)
  const closedByUser = useRef(false)
  const navigationResolver = useRef<((allowed: boolean) => void) | null>(null)
  const waitForSave = useRef(false)
  const escapeIme = useEscapeImeGuard()
  const logTarget = `${relPath}${source ? ` (source: ${source})` : ""}`
  // 消滅の記録は 1 tick 遅らせ、同じ .md が戻ってきたら取り消す。StrictMode（dev）はマウント
  // 直後に mount → cleanup → mount を回すので、遅らせないと開くたびに偽の消滅が 1 行載り、
  // この語彙の意味が消える。#2027 の本物の remount では ProjectPathLink の state ごと作り
  // 直されて戻ってこないため、遅延分だけ遅れて確実に記録される。
  const pendingDismissal = useRef<{ timer: ReturnType<typeof setTimeout>; relPath: string } | null>(null)

  useEffect(() => {
    // 予約済みの消滅が同じ .md のものなら、それは上記の再マウントであって消滅ではない。
    // 別の .md なら本当に前のプレビューが消えているので、予約はそのまま発火させる。
    const pending = pendingDismissal.current
    const resumed = pending?.relPath === relPath
    if (pending && resumed) {
      clearTimeout(pending.timer)
      pendingDismissal.current = null
    }
    if (!resumed) record(`[md-preview] opened: ${logTarget}`)
    return () => {
      if (closedByUser.current) return
      const timer = setTimeout(() => {
        pendingDismissal.current = null
        record(`[md-preview] dismissed by unmount: ${logTarget}`)
      }, 0)
      pendingDismissal.current = { timer, relPath }
    }
  }, [relPath, logTarget])

  const saveStatus = file.saveState.status
  useEffect(() => { if (saveStatus === "saved") onSaved?.() }, [saveStatus, onSaved])

  const resolveNavigation = useCallback((allowed: boolean) => {
    const resolve = navigationResolver.current
    navigationResolver.current = null
    resolve?.(allowed)
  }, [])

  const closeFromUser = useCallback(() => {
    closedByUser.current = true
    record(`[md-preview] closed by user: ${logTarget}`)
    onOpenChange(false)
    resolveNavigation(true)
  }, [logTarget, onOpenChange, resolveNavigation])

  const dirty = !readOnly && content === undefined && file.draft !== null && file.draft !== file.text

  const requestCloseForNavigation = useCallback(() => new Promise<boolean>((resolve) => {
    resolveNavigation(false)
    navigationResolver.current = resolve
    if (file.saveState.status === "saving") {
      waitForSave.current = true
    } else if (dirty) {
      setConfirmDiscard(true)
    } else {
      closeFromUser()
    }
  }), [closeFromUser, dirty, file.saveState.status, resolveNavigation])

  // The file owner decides whether it can close; workspace focus only waits for that decision.
  useEffect(() => {
    if (!open) return
    return registerLeaveGuard?.(requestCloseForNavigation)
  }, [open, requestCloseForNavigation, registerLeaveGuard])

  useEffect(() => {
    if (!waitForSave.current || file.saveState.status === "saving") return
    const timer = setTimeout(() => {
      waitForSave.current = false
      if (file.saveState.status === "error") resolveNavigation(false)
      else if (dirty) setConfirmDiscard(true)
      else closeFromUser()
    }, 0)
    return () => clearTimeout(timer)
  }, [file.saveState.status, dirty, closeFromUser, resolveNavigation])

  useEffect(() => () => resolveNavigation(false), [resolveNavigation])

  const handleOpenChange = (next: boolean) => {
    if (!next) {
      if (file.saveState.status === "saving") return
      if (dirty) {
        setConfirmDiscard(true)
        return
      }
      closeFromUser()
      return
    }
    onOpenChange(next)
  }

  const body = (
    <>
      {content !== undefined ? (
        <MarkdownDoc filename={relPath.split("/").pop() ?? relPath} value={content} defaultOpen />
      ) : file.status === "loading" ? (
        <span className="flex items-center gap-2 text-muted-foreground">
          <Loader2 className="size-4 shrink-0 animate-spin" />
          {uiT("読み込んでいます…")}</span>
      ) : file.status === "error" || (file.status === "missing" && !missingAsEmpty) ? (
        <p className="text-muted-foreground">{file.status === "missing" ? (missingMessage ?? uiT("ファイルを読み込めませんでした。")) : (loadErrorMessage ?? uiT("ファイルを読み込めませんでした。"))}</p>
      ) : (
        <>
          {/* 空ファイルの注記はカードの外に出す。本文に混ぜると編集 → 保存でこの文言
              そのものを実ファイルへ書き込んでしまう。判定はディスクの本文（text）で
              行い、編集中の draft では出し入れしない。 */}
          {file.text === "" && <p className="mb-2 text-muted-foreground">{uiT("（内容がありません）")}</p>}
          <MarkdownDoc filename={title ?? relPath.split("/").pop() ?? relPath} defaultOpen {...file} onSave={readOnly ? undefined : file.onSave} />
        </>
      )}
    </>
  )

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      {/* 長文は本文だけをスクロールさせ、呼び出し元の操作欄は下に残す。 */}
      {/* 横の欄があるときは高さを固定し、本文が短くても欄が高さいっぱいを使えるようにする（#3106）。 */}
      <DialogContent showCloseButton={false} className={cn("flex flex-col", FILE_PREVIEW_SIZE, aside ? "h-[88vh]" : "max-h-[88vh]")}
        onOpenAutoFocus={focusDialogWindow}
        {...escapeIme.handlers}
        onEscapeKeyDown={(event) => {
          if (!onEscapeKeyDown || confirmDiscard) return
          if (escapeIme.fromIme(event)) {
            event.preventDefault()
            return
          }
          onEscapeKeyDown(event)
        }}>
        <FilePreviewHeader heading={heading} actions={actions} />
        {aside ? (
          <AsideColumns aside={aside} source={source}>{body}</AsideColumns>
        ) : (
          <div className="min-h-0 min-w-0 overflow-y-auto text-sm leading-relaxed">{body}</div>
        )}
        {footer && <div className="shrink-0 border-t border-border pt-3">{footer}</div>}
        {/* 確認は編集ダイアログの層の内側に置く。外側だと「キャンセル」のクリックで確認が開き直す（#3485）。 */}
        <AlertDialog open={confirmDiscard} onOpenChange={(next) => {
          setConfirmDiscard(next)
          if (!next) resolveNavigation(false)
        }}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{uiT("未保存の変更を破棄しますか？")}</AlertDialogTitle>
              <AlertDialogDescription>{uiT("保存していない編集内容は失われます。")}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>{uiT("キャンセル")}</AlertDialogCancel>
              <AlertDialogAction onClick={closeFromUser}>{uiT("破棄して閉じる")}</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </DialogContent>
    </Dialog>
  )
}

// 欄の幅はウィンドウのペイン幅と同じ流儀で保存し、同じ pane_layout の診断に残す（#3106）。
// ペインの幅計算には入れない: ダイアログの中の列であって、ウィンドウを分け合わないため。
function readAsideWidth(): { width: number; action: "restore" | "restore_invalid" | "storage_read_failed" } {
  try {
    const { width, valid } = parseDialogAsideWidth(window.localStorage.getItem(DIALOG_ASIDE_STORAGE_KEY))
    return { width, action: valid ? "restore" : "restore_invalid" }
  } catch {
    return { width: DIALOG_ASIDE.initial, action: "storage_read_failed" }
  }
}

function persistAsideWidth(width: number, action: "commit" | "reset"): void {
  try {
    window.localStorage.setItem(DIALOG_ASIDE_STORAGE_KEY, serializeDialogAsideWidth(width))
    recordAppDiagnostic({ event: "pane_layout", pane_id: DIALOG_ASIDE.id, pane_action: action, width })
  } catch {
    recordAppDiagnostic({ event: "pane_layout", pane_id: DIALOG_ASIDE.id, pane_action: "storage_write_failed" })
  }
}

/**
 * 本文と欄を左右に並べる。列を包む要素の幅が本文の最小幅 + 欄の最小幅に満たなければ縦に積む
 * （コンテナクエリ。JS では測らない）。欄の幅は CSS で本文の最小幅を残すよう抑える。
 */
function AsideColumns({ aside, source, children }: { aside: ReactNode; source?: string; children: ReactNode }) {
  useUiTranslation()
  const [restored] = useState(readAsideWidth)
  const [width, setWidth] = useState(restored.width)
  const [columns, setColumns] = useState<number>()
  const columnsRef = useRef<HTMLDivElement>(null)
  // ドラッグ中の最新幅と開始時の幅。確定・取り消しはこの 2 つで決める。
  const latest = useRef(width)
  const before = useRef(width)
  useEffect(() => {
    recordAppDiagnostic({ event: "pane_layout", pane_id: DIALOG_ASIDE.id, pane_action: restored.action, width: restored.width })
  }, [restored])
  const measure = () => {
    const measured = columnsRef.current?.clientWidth ?? 0
    setColumns(measured)
    return dialogAsideMaximum(measured)
  }
  const asideId = `md-preview-aside${source ? `-${source}` : ""}`
  return (
    <div className="@container min-h-0 flex-1">
      <div ref={columnsRef} className="flex h-full min-h-0 flex-col gap-3 @min-[800px]:flex-row @min-[800px]:gap-0">
        <div className="min-h-0 min-w-0 flex-1 overflow-y-auto text-sm leading-relaxed @min-[800px]:pr-4">{children}</div>
        <div className="hidden @min-[800px]:flex">
          <ResizeHandle
            label={uiT(DIALOG_ASIDE.label)} controls={asideId} side="right"
            value={width} min={DIALOG_ASIDE.min} max={columns ? dialogAsideMaximum(columns) : width} initial={DIALOG_ASIDE.initial}
            maxAtStart={measure}
            onBegin={() => { before.current = latest.current }}
            onWidth={(next, commit, reset) => {
              latest.current = next
              setWidth(next)
              if (commit) persistAsideWidth(next, reset ? "reset" : "commit")
            }}
            onFinish={(cancel) => {
              if (!cancel) return persistAsideWidth(latest.current, "commit")
              latest.current = before.current
              setWidth(before.current)
              recordAppDiagnostic({ event: "pane_layout", pane_id: DIALOG_ASIDE.id, pane_action: "cancel", width: before.current })
            }}
          />
        </div>
        <aside id={asideId} style={{ "--aside-width": `${width}px` } as CSSProperties}
          className="flex max-h-[45%] min-h-0 shrink-0 flex-col border-t border-border pt-3 @min-[800px]:max-h-none @min-[800px]:w-[min(var(--aside-width),calc(100%-480px))] @min-[800px]:border-t-0 @min-[800px]:border-l @min-[800px]:pt-0 @min-[800px]:pl-4">
          {aside}
        </aside>
      </div>
    </div>
  )
}
