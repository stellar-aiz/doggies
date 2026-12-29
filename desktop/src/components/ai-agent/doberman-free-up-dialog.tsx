// 容量を減らすダイアログ（#3209）。`doggies doberman groom`（#3203、LLM 不使用）を 3 段で使う:
//
//   plan    … 候補を規則ごとのアコーディオンに並べる。最初は何も選ばず、どれも閉じている
//   confirm … 選んだ件数・サイズを規則ごとのアコーディオンで出し、元に戻せないこと・同期フォルダの注意を出してから消す
//   result  … 消したもの・消さなかったもの（理由つき）・消せなかったもの
//
// 形は import-project-dialog の整理（#1932）に揃える。削除の実行中は閉じさせない（途中で
// 画面が消えると、どこまで消したかが分からなくなる）。プロセスは ONE_SHOT で、閉じても止まらない。
// CLI は選んだものが 1 件でも消えなければ終了コード 1 を返すが、結果の 1 行は同じく出るので、その結果を読んで
// 消した分と消さなかった分の両方を出す（「失敗しました」だけにしない、#3256）。
// 候補は `--progress` で調べ終えた単位（会議フォルダ・実行ログ・会話用フォルダ）から出し、すぐ開いて選べる（#3607）。
// 調べ終えていない規則は「調査中」。選んだ候補が 1 件でもあれば、ほかの単位を調べている間でも確認へ進める
// （候補の一覧は保存しない。CLI が id から場所を組み立て直し、条件を調べ直して消す。Issue #350）。確認へ進んだ時点の
// 選んだ候補を固定し、確認・削除・結果の表示はその候補で行う（確認中に調査が終わっても落ちても変わらない）。
// 調べられなかった単位の規則は「調べられませんでした」で、ほかの単位の候補は選べる。全単位が調べられなかったときと、
// CLI を起動できない・結果が返らないときだけ「候補を調べられませんでした」と「再試行」を出す。
// 調べ直すまで開閉と選択は保ち、調べ直したら古い実行の応答は捨てる。
// 文言は CLI の日本語（reason_text / loses / notice）ではなく画面の辞書から出す（英語表示のため）。

import { useEffect, useState } from "react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from "@/components/ui/accordion"
import { EmptyNote, LoadingNote } from "@/components/ai-agent/doc-note"
import { Notice } from "@/components/ai-agent/notice"
import { REPO_ROOT } from "@/lib/repoRoot"
import { formatBytes } from "@/lib/format-bytes"
import {
  runDobermanGroomApply,
  runDobermanGroomPlan,
  type DobermanGroomCandidate,
  type DobermanGroomPlan,
  type DobermanGroomProgress,
  type DobermanGroomReport,
} from "@/lib/doberman"

// 会議素材の走査は一括。表示だけ会議単位にし、削除時は確認済みの個別 ID を渡す。
const MATERIAL_RULES = [1, 2, 3, 9]
const displayRule = (rule: number) => MATERIAL_RULES.includes(rule) ? 1 : rule
const RULE_TEXT: Record<number, [string, string]> = {
  1: ["議事録の素材", "録音・文字起こし本文・途中経過が共有先からも消え、素材から議事録を作り直せなくなります。議事録は残ります。"],
  // 4 は端末内の終了済みの実行ログ。件数・日数によらず選べる（Issue #571）。
  4: ["この端末に残る終了済みの実行ログです", "doctor が遡れる履歴"],
  5: ["30日以上使っていない会話の会話用フォルダです", "接続先が覚えている会話の続き（続けるには、この会話から新しく始めます）"],
  // 6（旧目次）と 8（案件内の旧実行ログ）は欠番（Issue #572 で容量の整理から外した）。7 は欠番（Issue #567 で 1〜3 に統合）。
}

/** 画面が出す規則の番号。調べ終えるまで、どの規則も「調査中」として見出しだけ出す。 */
const RULES = Object.keys(RULE_TEXT).map(Number)

/** 消さなかった・消せなかった理由名の表示。未知の名前は原文のまま出す（黙らせない）。 */
const REASON_LABELS: Record<string, string> = {
  missing: "ファイルが見つからなかったため",
  too_recent: "まだ 30 日経っていないため",
  linked_entry: "リンクのため、たどらずに残しました",
  unexpected_entry_type: "ファイルとフォルダの種類が変わっていたため",
  session_busy: "その会議を処理中のため",
  session_lock_unavailable: "会議のロックを確かめられなかったため",
  run_active: "実行中のため",
  summary_unreadable: "実行状態を確認できないため",
  run_state_unknown: "実行が終わったか確認できないため",
  path_not_allowed: "削除してよい場所ではないため",
  conversation_busy: "その会話を使っているため",
  conversation_lock_unavailable: "会話のロックを確かめられなかったため",
  conversation_missing: "会話が見つからなくなったため",
  history_unreadable: "会話の履歴を読めなかったため",
  chat_record_unreadable: "会話の記録を読めなかったため",
  session_tmp_unavailable: "会話用フォルダの置き場を確かめられなかったため",
  // OS が削除を拒んだ理由（同期フォルダでは、同期中やほかのアプリの使用中に出る）。
  access_denied: "アクセスが拒否されたため（同期中、またはほかのアプリで使用中の可能性があります）",
  in_use: "ほかのアプリが使用中のため",
  os_error: "OS のエラーで消せなかったため",
}

const reasonLabel = (reason: string) => (REASON_LABELS[reason] ? uiT(REASON_LABELS[reason]) : reason)


/** `20261005-100000` → `2026-10-05 10:00`。形が違えば原文。 */
function stampText(stamp: string): string {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})\d{2}/.exec(stamp)
  return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}` : stamp
}

/** `2026-10-05T10:00:00` → `2026-10-05 10:00`。形が違えば原文。 */
function isoText(value: string): string {
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(value)
  return m ? `${m[1]} ${m[2]}` : value
}

type Labelled = Pick<DobermanGroomCandidate, "id" | "rule" | "path" | "last_used">

/** 候補が何であるか（会議の日時と名前、実行ログの犬と日時、または会話の種別と最後に使った日時）。 */
function candidateLabel(item: Labelled): string {
  if (item.rule === 5) {
    // id は `r5:{種別}:{会話の鍵}:{パスの形}`（path は会話用フォルダの名前だけで、何の会話かは表さない）。
    const dog = item.id.split(":")[1] ?? ""
    return uiT("会話 {{dog}} · 最後に使った日時 {{date}}", { dog, date: isoText(item.last_used ?? "") })
  }
  const parts = item.path.split("/")
  const [parent, name] = parts.slice(-2)
  if (item.rule === 4) return uiT("実行ログ {{dog}} · {{date}}", { dog: parent, date: stampText(name) })
  return uiT("会議 {{date}} · {{name}}", { date: stampText(parent), name })
}

const messageOf = (e: unknown) => (e instanceof Error ? e.message : String(e))
const sizeOf = (items: { size_bytes: number }[]) => items.reduce((sum, item) => sum + item.size_bytes, 0)

function CandidateRow({ item, checked, onChange, label }: {
  label?: string
  item: Labelled & Pick<DobermanGroomCandidate, "size_bytes">
  checked?: boolean
  onChange?: (checked: boolean) => void
}) {
  useUiTranslation()
  return (
    <div className="flex items-start gap-2 border-b py-2 last:border-b-0">
      {onChange && (
        <Checkbox
          aria-label={uiT("{{value0}} を削除の対象にする", { value0: label ?? item.path })}
          className="mt-0.5"
          checked={checked}
          onCheckedChange={(next) => onChange(next === true)}
        />
      )}
      <div className="min-w-0 flex-1">
        <p className="flex justify-between gap-2 text-sm">
          {/* 折り返す（狭い幅でも会話の最後に使った日時を切らない、#3364） */}
          <span className="min-w-0 break-words">{label ?? candidateLabel(item)}</span>
          <span className="shrink-0 tabular-nums text-muted-foreground">{formatBytes(item.size_bytes)}</span>
        </p>
        {!label && <p className="truncate font-mono text-xs text-muted-foreground">{item.path}</p>}
      </div>
    </div>
  )
}

function selectionRows(items: DobermanGroomCandidate[]) {
  const rows = new Map<string, DobermanGroomCandidate[]>()
  for (const item of items) {
    const key = displayRule(item.rule) === 1 ? item.path.slice(0, item.path.lastIndexOf("/")) : item.id
    const row = rows.get(key)
    if (row) row.push(item)
    else rows.set(key, [item])
  }
  return [...rows.values()]
}

/**
 * 規則 1 つ分のアコーディオン（#3607）。閉じていても理由・件数・合計サイズが分かる。
 * `state` が `pending` は調べ終えていない規則、`failed` は調べられなかった規則（Issue #350）で、どちらも開けず選べない。
 * `selected` / `onToggle` を渡すと（候補の段）、規則ごとと 1 件ごとに選べる。チェックボックスは開閉のボタンの外に
 * 置く（ボタンの中にボタンを入れない）。
 */
function RuleGroup({ rule, items, state = "ready", selected, onToggle }: {
  rule: number
  items: DobermanGroomCandidate[]
  state?: RuleState
  selected?: string[]
  onToggle?: (ids: string[], checked: boolean) => void
}) {
  useUiTranslation()
  const [reason, loses] = RULE_TEXT[rule] ?? [items[0]?.reason_text ?? String(rule), items[0]?.loses ?? ""]
  const ids = items.map((item) => item.id)
  const rows = selectionRows(items)
  const ready = state === "ready"
  return (
    <AccordionItem value={String(rule)} disabled={!ready} role="group" aria-label={uiT(reason)}
      className="rounded-md border px-3 last:border-b">
      <div className="flex items-start gap-2">
        {selected && onToggle && ready && (
          <Checkbox
            aria-label={uiT("{{value0}}: すべて選ぶ", { value0: uiT(reason) })}
            className="mt-2.5"
            checked={ids.every((id) => selected.includes(id))}
            onCheckedChange={(next) => onToggle(ids, next === true)}
          />
        )}
        {/* AccordionTrigger の見出しは幅を持たないので、外側で行の残りを渡す（件数とサイズを右端に揃える） */}
        <div className="min-w-0 flex-1">
        <AccordionTrigger className="min-w-0 py-2">
          <span className="min-w-0 flex-1">
            <span className="flex justify-between gap-2">
              <span>{uiT(reason)}</span>
              <span className={state === "failed" ? "shrink-0 text-destructive" : "shrink-0 tabular-nums text-muted-foreground"}>
                {state === "pending" && uiT("調査中")}
                {state === "failed" && uiT("調べられませんでした")}
                {ready && uiT("{{count}} 件・{{size}}", { count: rows.length, size: formatBytes(sizeOf(items)) })}
              </span>
            </span>
            {loses && <span className="block text-xs font-normal text-muted-foreground">{uiT("消すと失うもの: {{value0}}", { value0: uiT(loses) })}</span>}
          </span>
        </AccordionTrigger>
        </div>
      </div>
      <AccordionContent className={selected ? "pb-2 pl-6" : "pb-2"}>
        {rows.map((row) => {
          const first = row[0]
          const label = rule === 1 ? uiT("会議 {{date}} · {{name}}", {
            date: stampText(first.path.split("/").slice(-2)[0]),
            name: row.map((item) => item.path.split("/").at(-1)).join(" · "),
          }) : undefined
          return (
            <CandidateRow key={first.id} item={{ ...first, size_bytes: sizeOf(row) }} label={label}
              checked={selected && row.every((item) => selected.includes(item.id))}
              onChange={onToggle && ((checked) => onToggle(row.map((item) => item.id), checked))} />
          )
        })}
      </AccordionContent>
    </AccordionItem>
  )
}

type RuleState = "ready" | "pending" | "failed"

/** 規則ごとに分ける（規則の順）。`pending`・`failed` の規則は候補が無くても見出しを出す。 */
function groupByRule(items: DobermanGroomCandidate[], pending: number[] = [], failed: number[] = []) {
  const waiting = pending.map(displayRule)
  const errors = failed.map(displayRule)
  return [...new Set([...items.map((item) => displayRule(item.rule)), ...waiting, ...errors])]
    .sort((a, b) => a - b)
    .map((rule) => ({
      rule,
      items: items.filter((item) => displayRule(item.rule) === rule),
      state: (errors.includes(rule) ? "failed" : waiting.includes(rule) ? "pending" : "ready") as RuleState,
    }))
}

/** 理由つきの 1 行（消さなかったもの・消せなかったもの）。候補が引ければ何であるかも出す。 */
function OutcomeRow({ id, reason, candidate }: { id: string; reason: string; candidate?: DobermanGroomCandidate }) {
  useUiTranslation()
  return (
    <div className="border-b py-2 last:border-b-0">
      <p className="break-words text-sm">{candidate ? candidateLabel(candidate) : id}</p>
      <p className="text-xs text-muted-foreground">{reasonLabel(reason)}</p>
    </div>
  )
}

type GroomScan =
  | { status: "scanning"; progress: DobermanGroomProgress }
  | { status: "ready"; plan: DobermanGroomPlan }
  | { status: "failed"; error: string }

const initialScan: GroomScan = { status: "scanning", progress: { scannedRules: [], candidates: [] } }

/**
 * 開いている間だけ描く（呼び出し側が `open && <DobermanFreeUpDialog …/>` で置く）。state は開くたびに空から始まる。
 * onApplied は削除が終わったら呼ぶ（1 件も消えなくても。ツリーと整備の件数を取り直させる、#3258）。
 */
export function DobermanFreeUpDialog({ projectDir, onClose, onApplied }: { projectDir: string; onClose: () => void; onApplied?: () => void }) {
  useUiTranslation()
  const [scan, setScan] = useState<GroomScan>(initialScan)
  const [openRules, setOpenRules] = useState<string[]>([])
  const [openConfirmRules, setOpenConfirmRules] = useState<string[]>([])
  const [reloads, setReloads] = useState(0)
  const [selected, setSelected] = useState<string[]>([])
  // 確認へ進んだ時点の選んだ候補（Issue #350）。確認・削除・結果はこれを使い、調査の状態が変わっても動かさない。
  const [confirmed, setConfirmed] = useState<DobermanGroomCandidate[] | null>(null)
  const [applying, setApplying] = useState(false)
  const [applyError, setApplyError] = useState<string | null>(null)
  const [report, setReport] = useState<DobermanGroomReport | null>(null)

  const step: "plan" | "confirm" | "result" = report ? "result" : confirmed ? "confirm" : "plan"

  // 候補は開くたび・調べ直すたびに取り直す。古い応答は捨てる。
  // CLI の起動は microtask まで遅らせ、それまでに片付けられた effect からは起動しない。StrictMode の
  // 開発時は effect が「実行 → 片付け → 実行」と続くので、すぐ起動すると groom の調査が 2 本同時に走る（#3455）。
  useEffect(() => {
    let current = true
    queueMicrotask(() => {
      if (!current) return
      runDobermanGroomPlan({
        repoRoot: REPO_ROOT,
        projectDir,
        onProgress: (next) => { if (current) setScan({ status: "scanning", progress: next }) },
      }).then(
        (next) => {
          if (!current) return
          // どの規則も調べられなかったときだけ、候補の段を失敗にする（1 つでも調べられた単位があれば選べる。Issue #350）。
          const failed = new Set(next.failed_units.flatMap((item) => item.rules))
          if (RULES.every((rule) => failed.has(rule))) {
            setScan({ status: "failed", error: next.failed_units.map((item) => item.reason).join(", ") })
          } else {
            setScan({ status: "ready", plan: next })
          }
        },
        (e: unknown) => { if (current) setScan({ status: "failed", error: messageOf(e) }) },
      )
    })
    return () => { current = false }
  }, [projectDir, reloads])

  /** 調べ直す。古い調査の id は持ち越さない（選択も開閉も空に戻す）。 */
  const reload = () => {
    setScan(initialScan)
    setSelected([])
    setOpenRules([])
    setOpenConfirmRules([])
    setConfirmed(null)
    setApplyError(null)
    setReloads((n) => n + 1)
  }

  const handleOpenChange = (next: boolean) => {
    if (!next && !applying) onClose()
  }

  // 最後の結果が届けばそれを使う。届くまでは途中経過の候補を出す（どちらも選んで確認へ進める）。
  const candidates = scan.status === "scanning" ? scan.progress.candidates : scan.status === "ready" ? scan.plan.candidates : []
  const pendingRules = scan.status === "scanning" ? RULES.filter((rule) => !scan.progress.scannedRules.includes(rule)) : []
  const failedRules = scan.status === "ready" ? scan.plan.failed_units.flatMap((item) => item.rules) : []
  const chosen = confirmed ?? candidates.filter((item) => selected.includes(item.id))
  const chosenCount = selectionRows(chosen).length
  const chosenBytes = sizeOf(chosen)
  const groups = groupByRule(candidates, pendingRules, failedRules)
  const canConfirm = chosen.length > 0

  const toggle = (ids: string[], checked: boolean) =>
    setSelected((prev) => (checked ? [...new Set([...prev, ...ids])] : prev.filter((id) => !ids.includes(id))))

  const handleApply = async () => {
    if (!canConfirm) return
    setApplying(true)
    setApplyError(null)
    try {
      setReport(await runDobermanGroomApply({ repoRoot: REPO_ROOT, projectDir, ids: chosen.map((item) => item.id) }))
    } catch (e) {
      setApplyError(messageOf(e))
    } finally {
      setApplying(false)
      // 失敗でも途中まで消えていることがあるので、終わればいつも取り直させる。
      onApplied?.()
    }
  }

  // 結果の行は、確認へ進んだときの候補から何であるかを補う。
  const byId = new Map(chosen.map((item) => [item.id, item]))
  const kept = report?.kept ?? []

  // 候補の段の説明は、候補があると分かってから出す（0 件のときは「見つかりませんでした」だけにする。#3258）。
  const described = step !== "plan" || candidates.length > 0

  return (
    <Dialog open onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-2xl" showCloseButton={!applying} {...(described ? {} : { "aria-describedby": undefined })}>
        <DialogHeader>
          <DialogTitle>
            {step === "plan" && uiT("容量を減らす")}
            {step === "confirm" && uiT("削除の確認")}
            {step === "result" && uiT("削除の結果")}
          </DialogTitle>
          {described && (
            <DialogDescription>
              {step === "plan" && uiT("消してよい候補を選んでください。選んだものだけを削除します。最初は何も選ばれていません。")}
              {step === "confirm" && uiT("削除する前に、次の点を確認してください。")}
              {step === "result" && uiT("選んだ候補の削除結果です。削除しなかったものは理由とともに表示します。")}
            </DialogDescription>
          )}
        </DialogHeader>

        {step === "plan" && (
          <div className="space-y-4">
            {scan.status === "scanning" && <LoadingNote>{uiT("候補を調べています…")}</LoadingNote>}
            {scan.status === "failed" && (
              <Notice role="alert">
                {uiT("候補を調べられませんでした: {{value0}}", { value0: scan.error })}
              </Notice>
            )}
            {scan.status === "ready" && candidates.length === 0 && failedRules.length === 0 && <EmptyNote>{uiT("消してよい候補は見つかりませんでした。")}</EmptyNote>}
            {groups.length > 0 && (
              <Accordion type="multiple" value={openRules} onValueChange={setOpenRules}
                className="max-h-[50vh] space-y-2 overflow-y-auto pr-1">
                {groups.map(({ rule, items, state }) => (
                  <RuleGroup key={rule} rule={rule} items={items} state={state} selected={selected} onToggle={toggle} />
                ))}
              </Accordion>
            )}
            {candidates.length > 0 && (
              <p className="text-sm" role="status">
                {uiT("選択: {{count}} 件・{{size}}", { count: chosenCount, size: formatBytes(chosenBytes) })}
              </p>
            )}
          </div>
        )}

        {step === "confirm" && (
          <div className="space-y-4">
            <p className="text-sm font-medium">
              {uiT("{{count}} 件（{{size}}）を削除します。", { count: chosenCount, size: formatBytes(chosenBytes) })}
            </p>
            <Accordion type="multiple" value={openConfirmRules} onValueChange={setOpenConfirmRules}
              className="max-h-64 space-y-2 overflow-y-auto pr-1">
              {groupByRule(chosen).map(({ rule, items }) => <RuleGroup key={rule} rule={rule} items={items} />)}
            </Accordion>
            <Notice role="status">
              <ul className="list-disc space-y-1 pl-4">
                <li>{uiT("削除は元に戻せません。")}</li>
                <li>{uiT("OneDrive などの同期フォルダでは、共有している全員の手元から消えます。")}</li>
                <li>{uiT("サイズは論理サイズです。手元に実体が無いファイルは、消しても手元の空きは増えません。")}</li>
              </ul>
            </Notice>
            {applying && (
              <LoadingNote>
                {uiT("削除しています…（同期フォルダでは時間がかかることがあります）")}{" "}
                {uiT("削除が終わるまで、この画面は閉じられません。")}
              </LoadingNote>
            )}
            {applyError && (
              <Notice role="alert">
                {uiT("削除できませんでした: {{value0}}", { value0: applyError })}
              </Notice>
            )}
          </div>
        )}

        {step === "result" && report && (
          <div className="space-y-4">
            <div className="space-y-1">
              <p className="text-sm font-medium">
                {uiT("削除しました: {{count}} 件（{{size}}）", { count: report.deleted.length, size: formatBytes(report.freed_bytes) })}
              </p>
              {report.deleted.some((item) => displayRule(item.rule) === 1) && (
                <p className="text-xs text-muted-foreground">{uiT("削除結果はファイル・フォルダごとに表示します。")}</p>
              )}
              {report.deleted.length === 0 ? (
                <p className="text-xs text-muted-foreground">{uiT("削除したものはありません。")}</p>
              ) : (
                <div className="max-h-48 overflow-y-auto pr-1">
                  {/* 結果の行は id・パス・サイズしか持たないので、会話の最後に使った日時などは確認した候補から補う（#3364） */}
                  {report.deleted.map((item) => (
                    <CandidateRow key={item.id} item={{ ...byId.get(item.id), ...item }} />
                  ))}
                </div>
              )}
            </div>
            {kept.length > 0 && (
              <div className="space-y-1">
                <p className="text-sm font-medium">{uiT("削除しなかったもの（{{count}} 件）", { count: kept.length })}</p>
                <div className="max-h-40 overflow-y-auto pr-1">
                  {kept.map((item) => <OutcomeRow key={item.id} id={item.id} reason={item.reason} candidate={byId.get(item.id)} />)}
                </div>
              </div>
            )}
            {report.failed.length > 0 && (
              <Notice role="alert">
                <p className="font-medium">{uiT("削除できなかったもの（{{count}} 件）", { count: report.failed.length })}</p>
                {report.failed.map((item) => <OutcomeRow key={item.id} id={item.id} reason={item.reason} candidate={byId.get(item.id)} />)}
              </Notice>
            )}
          </div>
        )}

        <DialogFooter>
          {step === "plan" && (
            <>
              {scan.status === "failed" && <Button variant="outline" onClick={reload}>{uiT("再試行")}</Button>}
              <Button variant="outline" onClick={() => handleOpenChange(false)}>
                {candidates.length > 0 ? uiT("キャンセル") : uiT("閉じる")}
              </Button>
              {candidates.length > 0 && (
                <Button onClick={() => setConfirmed(chosen)} disabled={!canConfirm}>{uiT("削除の確認へ進む")}</Button>
              )}
            </>
          )}
          {step === "confirm" && (
            <>
              {applyError ? (
                <Button variant="outline" onClick={reload}>{uiT("候補を調べ直す")}</Button>
              ) : (
                <Button variant="outline" onClick={() => setConfirmed(null)} disabled={applying}>{uiT("戻る")}</Button>
              )}
              <Button variant="destructive" onClick={handleApply} disabled={applying || !!applyError || chosen.length === 0}>
                {applying ? uiT("削除しています…") : uiT("削除する")}
              </Button>
            </>
          )}
          {step === "result" && <Button onClick={() => handleOpenChange(false)}>{uiT("閉じる")}</Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
