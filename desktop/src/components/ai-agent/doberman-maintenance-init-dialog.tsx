// 標準の整理ルール（MAINTENANCE.md）を置くダイアログ（#9）。`doggies doberman maintenance-init`（LLM 不使用）を 2 段で使う:
//
//   confirm … `--dry-run` で置く予定の対象と標準の内容を出し、確かめてから置く。キャンセルすれば何も書かない
//
// 調べて置く対象は、呼び出し側（整備欄の「整理ルール」の行）が決めた targets だけにする。行に出ていない対象
// （整備定義が拒否されている対象など）を、ここで足さない。
//   result  … 置いた対象・置かなかった対象（理由つき）
//
// 形は doberman-free-up-dialog に揃える。置いている間は閉じさせない。成功・失敗は CLI の対象ごとの結果で判断し、
// 整備の件数の数え直し（onApplied）は表示の更新に使うだけにする。
// 対象ごとの説明は画面の辞書から出す（英語表示のため）。フォルダの名前と説明は CLI の値（標準のファイルの中身）をそのまま出す。

import { useEffect, useState } from "react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { LoadingNote } from "@/components/ai-agent/doc-note"
import { Notice } from "@/components/ai-agent/notice"
import { REPO_ROOT } from "@/lib/repoRoot"
import {
  runDobermanMaintenanceInitApply,
  runDobermanMaintenanceInitPlan,
  type DobermanMaintenanceInitReport,
  type DobermanSniffTarget,
} from "@/lib/doberman"

const TARGET_LABEL: Record<DobermanSniffTarget, () => string> = {
  minutes: () => uiT("議事録"),
  work: () => uiT("作業"),
  data: () => uiT("データ"),
}

/** 標準を置くと何が変わるか。データだけ、ファイルの無いときと動きが変わる（`data_bury.py`）。 */
const TARGET_EFFECT: Record<DobermanSniffTarget, () => string> = {
  minutes: () => uiT("今と同じく、日付の年月のフォルダで整理します。"),
  work: () => uiT("今と同じく、日付の年月のフォルダで整理します。"),
  data: () => uiT("これから直置きされるファイルを年月のフォルダの下にしまい、参考資料は Reference に分けます。今ある資料フォルダは動かしません。"),
}

/** 置かなかった理由の名前（`maintenance_init.py`）の表示。未知の名前は原文のまま出す。 */
function reasonText(reason: string): string {
  switch (reason) {
    case "exists": return uiT("既にあります")
    case "rejected": return uiT("今の整理ルールが決まりに合っていません")
    case "missing_target": return uiT("対象のフォルダがありません")
    case "unsafe_entry": return uiT("リンクなど、普通のファイルやフォルダではありません")
    case "io_error": return uiT("読み書きできませんでした")
    case "lock_busy": return uiT("別の書き込みが進行中です。少し待ってやり直してください。")
    default: return reason
  }
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

type Plan =
  | { status: "loading" }
  | { status: "ready"; report: DobermanMaintenanceInitReport }
  | { status: "failed"; error: string }

/**
 * 開いている間だけ描く（呼び出し側が `open && <DobermanMaintenanceInitDialog …/>` で置く）。
 * targets は行に出た対象。下見はこの対象だけを調べ、「置く」は下見で置けると分かった対象だけを渡す。
 * onApplied は置き終えたら呼ぶ（1 つも置けなくても。整備の件数を数え直させる）。
 */
export function DobermanMaintenanceInitDialog({ projectDir, targets, onClose, onApplied }: { projectDir: string; targets: DobermanSniffTarget[]; onClose: () => void; onApplied?: () => void }) {
  useUiTranslation()
  const [plan, setPlan] = useState<Plan>({ status: "loading" })
  const [reloads, setReloads] = useState(0)
  const [applying, setApplying] = useState(false)
  const [applyError, setApplyError] = useState<string | null>(null)
  const [report, setReport] = useState<DobermanMaintenanceInitReport | null>(null)

  // 開くたび・調べ直すたびに取り直す。古い応答は捨てる（StrictMode の二重実行で 2 本走らせないよう microtask まで遅らせる）。
  useEffect(() => {
    let current = true
    queueMicrotask(() => {
      if (!current) return
      runDobermanMaintenanceInitPlan({ repoRoot: REPO_ROOT, projectDir, targets }).then(
        (next) => { if (current) setPlan({ status: "ready", report: next }) },
        (e: unknown) => { if (current) setPlan({ status: "failed", error: messageOf(e) }) },
      )
    })
    return () => { current = false }
  }, [projectDir, targets, reloads])

  const planned = plan.status === "ready" ? plan.report.planned : []
  const handleOpenChange = (next: boolean) => {
    if (!next && !applying) onClose()
  }

  const reload = () => {
    setPlan({ status: "loading" })
    setApplyError(null)
    setReloads((n) => n + 1)
  }

  const handleApply = async () => {
    setApplying(true)
    setApplyError(null)
    try {
      setReport(await runDobermanMaintenanceInitApply({ repoRoot: REPO_ROOT, projectDir, targets: planned.map((item) => item.target) }))
    } catch (e) {
      setApplyError(messageOf(e))
    } finally {
      setApplying(false)
      onApplied?.()
    }
  }

  const failed = report?.skipped.filter((item) => item.reason === "io_error" || item.reason === "unsafe_entry") ?? []
  const notPlaced = report?.skipped.filter((item) => !failed.includes(item)) ?? []

  return (
    <Dialog open onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-xl" showCloseButton={!applying}>
        <DialogHeader>
          <DialogTitle>{report ? uiT("整理ルールを置いた結果") : uiT("標準の整理ルールを置く")}</DialogTitle>
          <DialogDescription>
            {report
              ? uiT("置いたルールは次の整備から使われます。資料は動かしていません。")
              : uiT("整理ルールの無い対象に、標準のルールを置きます。今あるルールは変えません。")}
          </DialogDescription>
        </DialogHeader>

        {!report && (
          <div className="space-y-4">
            {plan.status === "loading" && <LoadingNote>{uiT("置く対象を調べています…")}</LoadingNote>}
            {plan.status === "failed" && <Notice role="alert">{uiT("置く対象を調べられませんでした: {{value0}}", { value0: plan.error })}</Notice>}
            {plan.status === "ready" && planned.length === 0 && (
              <p className="text-sm" role="status">{uiT("標準のルールを置ける対象はありません。")}</p>
            )}
            {planned.length > 0 && (
              <ul className="space-y-2" aria-label={uiT("置く対象")}>
                {planned.map((item) => (
                  <li key={item.target} className="space-y-1 rounded-xl border px-3 py-2.5">
                    <p className="text-sm font-medium">{TARGET_LABEL[item.target]()}</p>
                    <p className="text-xs">{TARGET_EFFECT[item.target]()}</p>
                    {item.folders.length > 0 && (
                      <ul className="list-disc pl-4 text-xs text-muted-foreground">
                        {item.folders.map((folder) => <li key={folder.name}><span className="font-medium">{folder.name}</span>: {folder.description}</li>)}
                      </ul>
                    )}
                    <p className="text-xs text-muted-foreground">{item.path}</p>
                  </li>
                ))}
              </ul>
            )}
            {applying && <LoadingNote>{uiT("整理ルールを置いています…")}</LoadingNote>}
            {applyError && <Notice role="alert">{uiT("整理ルールを置けませんでした: {{value0}}", { value0: applyError })}</Notice>}
          </div>
        )}

        {report && (
          <div className="space-y-3">
            {report.reason === "lock_busy" && <Notice role="alert">{reasonText("lock_busy")}</Notice>}
            {report.placed.length > 0 && (
              <div className="space-y-1">
                <p className="text-sm font-medium">{uiT("置きました")}</p>
                <ul className="list-disc pl-4 text-sm">
                  {report.placed.map((item) => <li key={item.target}>{TARGET_LABEL[item.target]()}: {item.path}</li>)}
                </ul>
              </div>
            )}
            {notPlaced.length > 0 && (
              <div className="space-y-1">
                <p className="text-sm font-medium">{uiT("置かなかった対象")}</p>
                <ul className="list-disc pl-4 text-sm">
                  {notPlaced.map((item) => <li key={item.target}>{TARGET_LABEL[item.target]()}: {reasonText(item.reason)}</li>)}
                </ul>
              </div>
            )}
            {failed.length > 0 && (
              <Notice role="alert">
                <p className="font-medium">{uiT("置けなかった対象")}</p>
                {failed.map((item) => <p key={item.target}>{TARGET_LABEL[item.target]()}: {reasonText(item.reason)}</p>)}
              </Notice>
            )}
          </div>
        )}

        <DialogFooter>
          {!report && (
            <>
              {(plan.status === "failed" || applyError) && <Button variant="outline" onClick={reload} disabled={applying}>{uiT("再試行")}</Button>}
              <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={applying}>{uiT("キャンセル")}</Button>
              {planned.length > 0 && (
                <Button onClick={handleApply} disabled={applying || !!applyError}>{applying ? uiT("置いています…") : uiT("置く")}</Button>
              )}
            </>
          )}
          {report && <Button onClick={() => handleOpenChange(false)}>{uiT("閉じる")}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
