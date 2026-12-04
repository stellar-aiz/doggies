import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, uiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
// 既存プロジェクトインポートダイアログ（#1229）。フォルダ選択 + org_id 入力（任意）で
// `doggies project import --ensure` を叩く（登録動詞の一本化・#1317、ensure は #1905）。
// WelcomePage・SettingsPage の「既存プロジェクトをインポート」から共通で使う。
//
// 標準フォルダの自動作成はユーザーのフォルダを書き換える操作なので、DialogDescription で
// 事前に告知する（作るのは欠けたフォルダだけで、既存ファイルは動かさない・#1905）。
//
// #1932 で「既存ファイルの整理」（`--restructure`）を opt-in で足した。整理は**無言では
// 動かさない**ため 3 ステップに分ける:
//
//   form   … フォルダ・種別・org と整理の opt-in（既定 OFF）。OFF なら従来と完全に同じ経路
//   plan   … AI の整理案を提示し、項目ごとに適用/除外を選ばせる（まだ何も動いていない）
//   result … 適用結果。moved だけでなく skipped も理由つきで必ず見せる
//
// LLM を回すのは plan 相の 1 turn だけで、適用相は CLI が保存済みプランを読むので 0 turn。
// 犬のゲート部品は流用しない — あれは犬に閉じた実装で、ここは import ダイアログ
// 族の素直な拡張として作る（#1932 の指示）。
//
// create-project-dialog.tsx と同型（page を持たないコントローラ例外、フォルダ選択は
// lib/dialog を直接呼ぶ）。#1229 以前は importProject() 単発ボタン即実行だったが、
// org_id を挟むため CreateProjectDialog と同じ「フォルダ選択→確認→実行」の2段フローに揃えた。

import { useState, type ReactNode } from "react"
import { Folder } from "lucide-react"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { ProjectTypeSelect } from "@/components/project-type-select"
import { chooseDirectory } from "@/lib/dialog"
import { getProjectType } from "@/lib/project-settings"
import { REPO_ROOT } from "@/lib/repoRoot"
import { useProjects } from "@/hooks/useProjects"
import { useOrgChoices } from "@/hooks/use-org-choices"
import { type ProjectType, type RestructureItem, type RestructurePlan, type RestructureReport } from "@/lib/projects"

/** CLI が返す cause（据え置き / 見送りの理由）の日本語ラベル。
 * 未知の cause は原文をそのまま出す（沈黙させない）。 */
const CAUSE_LABELS: Record<string, string> = {
  low_confidence: "AI が移動先を判断できなかったため",
  unknown_destination: "移動先を特定できなかったため",
  unsafe_path: "安全に移動できないパスのため",
  not_selected: "承認されなかったため",
  missing: "元のファイルが見つからなかったため",
  collision: "移動先に同名のファイルが既にあるため",
  error: "移動に失敗したため",
}

const causeLabel = (cause: string) => CAUSE_LABELS[cause] ? uiT(CAUSE_LABELS[cause]) : cause

/** 整理案 / 適用結果の 1 行。移動元・移動先・AI の理由を同じ形で見せる。 */
function ItemRow({
  item,
  destination,
  note,
  children,
}: {
  item: RestructureItem
  destination?: string
  note?: string
  children?: ReactNode
}) {
  useUiTranslation()
  return (
    <div className="flex items-start gap-2 border-b py-2 last:border-b-0">
      {children}
      <div className="min-w-0 flex-1">
        <p className="truncate font-mono text-xs">
          {item.source}
          {destination && <span className="text-muted-foreground"> → {destination}</span>}
        </p>
        <p className="text-xs text-muted-foreground">
          {note ? uiT(note) : uiT("{{value0}}（確信度 {{value1}}%）", { value0: item.reason, value1: Math.round(item.confidence * 100) })}
        </p>
      </div>
    </div>
  )
}

export function ImportProjectDialog({
  children,
  onRegistered,
}: {
  children: ReactNode
  /** レジストリ登録が成立した直後に、その絶対パスで呼ばれる（#1398）。
   * 呼び出し側が選択を移すかどうかを決める（サイドバーは移す / 設定画面は移さない）。 */
  onRegistered?: (projectPath: string) => void
}) {
  useUiTranslation()
  const { importProject, planRestructure, applyRestructure } = useProjects()
  const [open, setOpen] = useState(false)
  const orgs = useOrgChoices(open)
  const [path, setPath] = useState<string | null>(null)
  const [orgId, setOrgId] = useState("")
  const [projectType, setProjectType] = useState<ProjectType>("strategy")
  const [restructure, setRestructure] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const [plan, setPlan] = useState<RestructurePlan | null>(null)
  const [approved, setApproved] = useState<string[]>([])
  const [report, setReport] = useState<RestructureReport | null>(null)

  const step: "form" | "plan" | "result" = report ? "result" : plan ? "plan" : "form"

  const reset = () => {
    setPath(null)
    setOrgId("")
    setProjectType("strategy")
    setRestructure(false)
    setError(null)
    setBusy(false)
    setPlan(null)
    setApproved([])
    setReport(null)
  }

  const handleOpenChange = (next: boolean) => {
    setOpen(next)
    if (!next) reset()
  }

  const pickPath = async () => {
    // chooseDirectory() は失敗しうる（ダイアログを開けない等）。catch しないと
    // unhandled rejection になる（#952 と同種）。
    try {
      const selected = await chooseDirectory()
      if (!selected) return
      setPath(selected)
      // 既に .doggies/settings.json に種別が設定済みのフォルダなら、その値を
      // 初期選択にする（既定値 strategy で既存の種別を黙って上書きしないため）。
      // 読み取り失敗は prefill を諦めるだけでインポート自体は妨げない。
      try {
        const existing = await getProjectType(REPO_ROOT, selected)
        if (existing) setProjectType(existing)
      } catch {
        // best-effort prefill
      }
    } catch (e) {
      setError(errorUiMessage(e))
    }
  }

  const canImport = !!path && !busy
  const handleImport = async () => {
    if (!path) return
    setBusy(true)
    setError(null)
    if (!restructure) {
      // opt-in OFF（既定）は従来のインポートと完全に同一経路（#1932 AC-2）。
      try {
        await importProject(path, orgId.trim() || undefined, projectType)
      } catch (e) {
        // 失敗の理由は CLI が error イベントで返す。provider は共有 state に載せないので
        // （#1967）、受け取ってこのダイアログの中に留める（固定文言で潰さない）。
        setError(errorUiMessage(e))
        return
      } finally {
        setBusy(false)
      }
      onRegistered?.(path)
      handleOpenChange(false)
      return
    }
    // 登録は整理相の**前**に済んでいる（#1906 のイベント順）。したがって整理案の成否に
    // かかわらず登録は成立しており、(a) ここで登録を通知してよく（#1398）、(b) この後で
    // 失敗したのは整理案の作成だけなので、インポート自体は成立していることが分かる文言にする。
    onRegistered?.(path)
    try {
      const next = await planRestructure(path, orgId.trim() || undefined, projectType)
      if (!next) {
        setError(uiMessage("インポートは完了しましたが、整理案の作成に失敗しました。整理は後から実行できます。"))
        return
      }
      setPlan(next)
      // 既定は全件チェック。提示 + 明示ボタンが承認行為なので、除外は個別に外す形にする。
      setApproved(next.items.map((item) => item.source))
    } catch (e) {
      const detail = e instanceof Error ? e.message : String(e)
      setError(uiMessage("インポートは完了しましたが、整理案の作成に失敗しました: {{value0}}", { value0: detail }))
    } finally {
      setBusy(false)
    }
  }

  const toggle = (source: string, checked: boolean) => {
    setApproved((prev) => (checked ? [...prev, source] : prev.filter((s) => s !== source)))
  }

  const handleApply = async () => {
    if (!path || approved.length === 0) return
    setBusy(true)
    setError(null)
    try {
      const next = await applyRestructure(path, approved)
      if (!next) {
        setError(uiMessage("整理の適用に失敗しました。ファイルは移動されていない可能性があります。"))
        return
      }
      setReport(next)
    } catch (e) {
      const detail = e instanceof Error ? e.message : String(e)
      setError(uiMessage("整理の適用に失敗しました: {{value0}}", { value0: detail }))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>{children}</DialogTrigger>
      <DialogContent className={step === "form" ? "max-w-md" : "max-w-2xl"}>
        <DialogHeader>
          <DialogTitle>
            {step === "form" && uiT("既存プロジェクトをインポート")}
            {step === "plan" && uiT("既存ファイルの整理案")}
            {step === "result" && uiT("整理の結果")}
          </DialogTitle>
          <DialogDescription>
            {step === "form" &&
              uiT("既存のプロジェクトフォルダを選択して管理対象に追加します。不足している標準フォルダ（0_KeyContext 等）は自動作成されます。既存のファイルには触れません。")}
            {step === "plan" &&
              uiT("インポートは完了しています。ここで承認した項目だけを移動します。チェックを外した項目と「移動しません」の項目は元の場所に残ります。")}
            {step === "result" && uiT("承認した項目の移動結果です。移動しなかったものは理由とともに残しています。")}
          </DialogDescription>
        </DialogHeader>

        {step === "form" && (
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>{uiT("プロジェクトフォルダ")}</Label>
              <div className="flex items-center gap-2">
                <Button variant="outline" onClick={pickPath} disabled={busy}>
                  <Folder className="mr-2 h-4 w-4" />
                  {uiT("フォルダを選択")}</Button>
                <span className="min-w-0 flex-1 truncate font-mono text-xs text-muted-foreground">
                  {path ?? uiT("未選択")}
                </span>
              </div>
            </div>
            <div className="space-y-2">
              <Label>{uiT("プロジェクト種別")}</Label>
              <ProjectTypeSelect value={projectType} onChange={setProjectType} disabled={busy} />
              <p className="text-xs text-muted-foreground">
                {uiT("ソフトウェア開発では、常駐する犬がシェパードとパグに切り替わります。")}</p>
            </div>
            <div className="space-y-2">
              <Label htmlFor="import-project-org-id">{uiT("所属（org・任意）")}</Label>
              <Input
                id="import-project-org-id"
                list="import-project-org-id-options"
                value={orgId}
                onChange={(e) => setOrgId(e.target.value)}
                placeholder={uiT("例: acme（同じ所属の他プロジェクトと通知先の設定を共有）")}
                disabled={busy}
              />
              <datalist id="import-project-org-id-options">
                {orgs.options.map(({ id, name }) => (
                  <option key={id} value={id} label={name ?? undefined} />
                ))}
              </datalist>
              <p className="text-xs text-muted-foreground">
                {orgs.defaultName
                  ? uiT("空欄なら既定の所属（{{value0}}）になります。登録済みのプロジェクトは今の所属のままです。", { value0: orgs.defaultName })
                  : uiT("空欄なら既定の所属になります。登録済みのプロジェクトは今の所属のままです。")}</p>
            </div>
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <Checkbox
                  id="import-project-restructure"
                  checked={restructure}
                  onCheckedChange={(checked) => setRestructure(checked === true)}
                  disabled={busy}
                />
                <Label htmlFor="import-project-restructure">{uiT("既存ファイルの整理を AI に提案させる")}</Label>
              </div>
              <p className="text-xs text-muted-foreground">
                {uiT("標準フォルダの外にあるファイルの整理案を AI が 1 回だけ作成します（LLM の実行費用がかかり、 数分かかることがあります）。案を確認して、承認した項目だけを移動します。")}</p>
            </div>
            {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}
          </div>
        )}

        {step === "plan" && plan && (
          <div className="space-y-4">
            {plan.items.length === 0 && plan.unclassified.length === 0 && (
              <p className="text-sm text-muted-foreground">{uiT("整理が必要なファイルは見つかりませんでした。")}</p>
            )}
            {plan.items.length > 0 && (
              <div className="space-y-1">
                <p className="text-sm font-medium">{uiT("移動する候補（")}{plan.items.length}{" " + uiT("件）")}</p>
                <div className="max-h-64 overflow-y-auto pr-1">
                  {plan.items.map((item) => (
                    <ItemRow key={item.source} item={item} destination={item.destination}>
                      <Checkbox
                        aria-label={uiT("{{value0}} を移動する", { value0: item.source })}
                        className="mt-0.5"
                        checked={approved.includes(item.source)}
                        onCheckedChange={(checked) => toggle(item.source, checked === true)}
                        disabled={busy}
                      />
                    </ItemRow>
                  ))}
                </div>
              </div>
            )}
            {plan.unclassified.length > 0 && (
              <div className="space-y-1">
                <p className="text-sm font-medium">{uiT("移動しません（")}{plan.unclassified.length}{" " + uiT("件）")}</p>
                <div className="max-h-40 overflow-y-auto pr-1">
                  {plan.unclassified.map((item) => (
                    <ItemRow key={item.source} item={item} note={causeLabel(item.cause)} />
                  ))}
                </div>
              </div>
            )}
            {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}
          </div>
        )}

        {step === "result" && report && (
          <div className="space-y-4">
            <div className="space-y-1">
              <p className="text-sm font-medium">{uiT("移動しました（")}{report.moved.length}{" " + uiT("件）")}</p>
              {report.moved.length === 0 ? (
                <p className="text-xs text-muted-foreground">{uiT("移動したファイルはありません。")}</p>
              ) : (
                <div className="max-h-48 overflow-y-auto pr-1">
                  {report.moved.map((item) => (
                    <ItemRow key={item.source} item={item} destination={item.moved_to} note={item.reason} />
                  ))}
                </div>
              )}
            </div>
            {report.skipped.length > 0 && (
              <div className="space-y-1">
                <p className="text-sm font-medium">{uiT("移動しませんでした（")}{report.skipped.length}{" " + uiT("件）")}</p>
                <div className="max-h-48 overflow-y-auto pr-1">
                  {report.skipped.map((item) => (
                    <ItemRow
                      key={item.source}
                      item={item}
                      note={item.message ? `${causeLabel(item.cause)}: ${item.message}` : causeLabel(item.cause)}
                    />
                  ))}
                </div>
              </div>
            )}
            {report.unclassified.length > 0 && (
              <div className="space-y-1">
                <p className="text-sm font-medium">{uiT("分類できませんでした（")}{report.unclassified.length}{" " + uiT("件）")}</p>
                <div className="max-h-40 overflow-y-auto pr-1">
                  {report.unclassified.map((item) => (
                    <ItemRow key={item.source} item={item} note={causeLabel(item.cause)} />
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        <DialogFooter>
          {step === "form" && (
            <>
              <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={busy}>
                {uiT("キャンセル")}</Button>
              <Button onClick={handleImport} disabled={!canImport}>
                {busy ? (restructure ? uiT("整理案を作成中…") : uiT("インポート中…")) : uiT("インポート")}
              </Button>
            </>
          )}
          {step === "plan" && (
            <>
              <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={busy}>
                {uiT("整理しない")}</Button>
              <Button onClick={handleApply} disabled={busy || approved.length === 0}>
                {busy ? uiT("移動中…") : uiT("選択した {{value0}} 件を移動", { value0: approved.length, count: approved.length })}
              </Button>
            </>
          )}
          {step === "result" && <Button onClick={() => handleOpenChange(false)}>{uiT("閉じる")}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
