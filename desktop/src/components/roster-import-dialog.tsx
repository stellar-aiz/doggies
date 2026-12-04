import { useCallback, useEffect, useState, type ReactNode } from "react"
import { ChevronDown, ChevronRight, Loader2 } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { chooseDirectory } from "@/lib/dialog"
import {
  recordRosterImportFailure, rememberRosterDir, rememberedRosterDir, runRosterImport,
  type RosterBundle, type RosterImport,
} from "@/lib/roster"
import { REPO_ROOT } from "@/lib/repoRoot"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { Notice } from "@/components/ai-agent/notice"

// 中央ヘッダー「名簿を取り込む」のダイアログ（#3621）。名簿の入口はここ 1 つ。
//
// 名簿のフォルダ（同期フォルダにある members.md と partners/）を選び、束ごと・人ごとにチェックして、
// 選択中の案件の 0_KeyContext/team.md へ取り込む。名簿の読み方・team.md の作り方・置き換えの規則は
// CLI（`doggies roster import`）が持ち、ここは入力と表示だけを持つ。名簿は編集しない。
//
// - 一覧は `--dry-run` が返す。開いたときは、team.md に入っている人にチェックが入っている（無ければ全員）
// - 束のチェックは画面上の近道で、CLI へ渡すのは一覧が返した人の key（人を持たない束は束そのもの）
// - team.md が既にあって内容が変わるときは、置き換えの確認を経てから `--yes` で実行する
// - 名簿のフォルダは前回の場所を画面側で覚える（core は場所を覚えない）

const TEAM_FILE = "0_KeyContext/team.md"

/** CLI の拒否理由を利用者の言葉にする。知らない理由は名前のまま出す（丸めない）。 */
function failureMessage(reason: string): string {
  switch (reason) {
    case "roster_not_found":
      return uiT("名簿が見つかりません。members.md か partners/ が入っているフォルダを選んでください。")
    case "symlink_rejected":
      return uiT("リンクになっているフォルダやファイルは読めません。")
    case "selected_bundle_unreadable":
      return uiT("前回取り込んだ束に、いま読めないものがあります。名簿を直してから開き直してください。このまま取り込むと、その束は team.md から外れます。")
    case "no_readable_bundle":
      return uiT("名簿に読めるファイルがありません。一覧の理由を確かめてください。")
    case "empty_selection":
      return uiT("前回選んだ人が名簿に 1 人も残っていません。取り込む人を選び直してください。")
    case "team_too_large":
      return uiT("選んだ内容が大きすぎるため取り込めません（team.md の上限 64 KiB）。人数を減らしてください。")
    case "project_not_registered":
      return uiT("この案件は登録されていないため取り込めません。")
    default:
      return uiT("名簿を取り込めませんでした（{{reason}}）", { reason })
  }
}

function bundleErrorMessage(reason: string): string {
  switch (reason) {
    case "duplicate_heading":
      return uiT("同じ見出しが 2 つあるため読めません")
    case "invalid_encoding":
      return uiT("UTF-8 ではないため読めません")
    case "file_too_large":
      return uiT("大きすぎるため読めません")
    case "symlink_rejected":
      return uiT("リンクのため読めません")
    case "invalid_name":
      return uiT("ファイル名に使えない文字があるため読めません")
    default:
      return uiT("読めません（{{reason}}）", { reason })
  }
}

const bundleLabel = (bundle: RosterBundle) => (bundle.kind === "members" ? uiT("自社の名簿") : bundle.name)

/** 束の中で選べるものの key（人を持たない束は束そのもの）。`--only` にそのまま渡す。 */
const keysOf = (bundle: RosterBundle) => (bundle.people.length > 0 ? bundle.people.map((person) => person.key) : [bundle.unit])

/** 一覧が「選んでいる」と返したものの key。 */
const selectedKeys = (bundles: RosterBundle[]) => new Set(bundles.flatMap((bundle) =>
  bundle.people.length > 0 ? bundle.people.filter((person) => person.selected).map((person) => person.key) : bundle.selected ? [bundle.unit] : []))

const sameKeys = (a: ReadonlySet<string>, b: ReadonlySet<string>) => a.size === b.size && [...a].every((key) => b.has(key))

function BundleRows({ bundle, selected, onToggle, disabled }: {
  bundle: RosterBundle
  selected: ReadonlySet<string>
  onToggle: (keys: string[], checked: boolean) => void
  disabled: boolean
}) {
  const keys = keysOf(bundle)
  const count = keys.filter((key) => selected.has(key)).length
  // 誰も選んでいない束は畳んで始める（件数だけ見せる）
  const [open, setOpen] = useState(count > 0)
  const id = `roster-${bundle.unit}`
  const hasPeople = bundle.people.length > 0
  const label = bundleLabel(bundle)
  return (
    <li className="space-y-1">
      <div className="flex items-center gap-2 text-sm">
        {hasPeople && !bundle.error ? (
          <button type="button" className="shrink-0 text-muted-foreground" onClick={() => setOpen((value) => !value)}
            aria-expanded={open} aria-label={open ? uiT("「{{name}}」を畳む", { name: label }) : uiT("「{{name}}」を開く", { name: label })}>
            {open ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
          </button>
        ) : <span className="size-4 shrink-0" />}
        <Checkbox id={id} disabled={disabled || !!bundle.error}
          checked={count === 0 ? false : count === keys.length ? true : "indeterminate"}
          onCheckedChange={(checked) => onToggle(keys, checked === true)} />
        <label htmlFor={id} className="min-w-0 flex-1 truncate font-medium">
          {label}
          {bundle.error
            ? <span className="ml-2 text-xs font-normal text-destructive">{bundleErrorMessage(bundle.error)}</span>
            : bundle.description && <span className="ml-2 text-xs font-normal text-muted-foreground">{bundle.description}</span>}
        </label>
        {hasPeople && !bundle.error && (
          <span className="shrink-0 text-xs text-muted-foreground">
            {uiT("{{selected}} / {{total}} 人", { selected: count, total: keys.length })}
          </span>
        )}
      </div>
      {hasPeople && open && !bundle.error && (
        <ul className="space-y-1 pl-12">
          {bundle.people.map(({ name, key }) => (
            <li key={key} className="flex items-center gap-2 text-sm">
              <Checkbox id={`roster-${key}`} disabled={disabled} checked={selected.has(key)}
                onCheckedChange={(checked) => onToggle([key], checked === true)} />
              <label htmlFor={`roster-${key}`} className="min-w-0 flex-1 truncate">{name}</label>
            </li>
          ))}
        </ul>
      )}
    </li>
  )
}

const OUTCOME: Record<"created" | "replaced" | "unchanged", () => string> = {
  created: () => uiT("team.md を作りました。新しい会話から反映されます。"),
  replaced: () => uiT("team.md を置き換えました。新しい会話から反映されます。"),
  unchanged: () => uiT("team.md は名簿と同じでした。何も変えていません。"),
}

function RosterImportForm({ projectDir, projectName }: { projectDir: string; projectName: string }) {
  useUiTranslation()
  const [folder, setFolder] = useState<string | null>(() => rememberedRosterDir())
  const [view, setView] = useState<RosterImport | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [outcome, setOutcome] = useState<string | null>(null)
  const [importError, setImportError] = useState<string | null>(null)
  const [previewing, setPreviewing] = useState(false)
  // reloads は名簿の読み直し、revision は一覧の畳み方と team.md の表示の作り直し（読み直し・取り込みのたびに進める）
  const [reloads, setReloads] = useState(0)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    if (!folder) return
    let cancelled = false
    runRosterImport(REPO_ROOT, projectDir, folder, { dryRun: true })
      .then((found) => {
        if (cancelled) return
        setView(found)
        setSelected(selectedKeys(found.bundles ?? []))
        setLoadError(null)
        setRevision((n) => n + 1)
      })
      .catch((error: unknown) => {
        if (cancelled) return
        const reason = error instanceof Error ? error.message : String(error)
        setView(null)
        setLoadError(reason)
        recordRosterImportFailure(projectDir, folder, reason)
      })
    return () => { cancelled = true }
  }, [projectDir, folder, reloads])

  const choose = async () => {
    const picked = await chooseDirectory()
    if (!picked) return
    rememberRosterDir(picked)
    setView(null)
    setLoadError(null)
    setOutcome(null)
    setImportError(null)
    setFolder(picked)
    setReloads((n) => n + 1)
  }

  const toggle = useCallback((keys: string[], checked: boolean) => {
    setOutcome(null)
    setSelected((prev) => {
      const next = new Set(prev)
      for (const key of keys) {
        if (checked) next.add(key)
        else next.delete(key)
      }
      return next
    })
  }, [])

  const run = async (yes: boolean) => {
    if (!folder) return
    setBusy(true)
    setImportError(null)
    setOutcome(null)
    try {
      const result = await runRosterImport(REPO_ROOT, projectDir, folder, { only: [...selected], yes })
      if (result.result === "not_replaced") {
        // 一覧を読んだ後に team.md ができた・変わった。置き換えは確認を経てからにする。
        setConfirming(true)
      } else if (result.result === "failed") {
        setImportError(failureMessage(result.reason ?? "missing_reason"))
      } else if (result.result !== "dry_run") {
        // 取り込んだ結果が、そのまま今の一覧（名簿を読み直さない）。team.md はいま名簿と同じになった。
        setOutcome(OUTCOME[result.result]())
        setView({ ...result, state: "same", missing: [] })
        setSelected(selectedKeys(result.bundles ?? []))
        setRevision((n) => n + 1)
      }
    } catch (error) {
      const reason = error instanceof Error ? error.message : String(error)
      setImportError(failureMessage(reason))
      recordRosterImportFailure(projectDir, folder, reason)
    } finally {
      setBusy(false)
    }
  }

  const bundles = view?.bundles ?? []
  const loading = !!folder && !view && !loadError
  const exists = view?.state === "same" || view?.state === "differs"
  const changed = !sameKeys(selected, selectedKeys(bundles))
  const failed = view?.result === "failed" ? view.reason ?? "missing_reason" : null
  // 今の選択で取り込むと team.md がどうなるか。empty = 誰も選んでいない / same = 変わらない / differs = 置き換わる /
  // absent = 新しくできる / unknown = 一覧が失敗で比べられていない（選び直せば取り込める場合は一覧を出したままにする）
  const status = selected.size === 0 ? "empty"
    : view?.state === "absent" ? "absent"
      : !exists ? "unknown"
        : view?.state === "same" && !changed ? "same" : "differs"
  const canImport = bundles.length > 0 && !busy && status !== "empty" && status !== "same"
  const missing = view?.missing ?? []

  return (
    <div className="space-y-3">
      <div className="space-y-1">
        <p className="text-xs text-muted-foreground">{uiT("名簿のフォルダ")}</p>
        <div className="flex items-center gap-2">
          <p className={`min-w-0 flex-1 truncate rounded-md border px-2 py-1 text-sm ${folder ? "font-mono" : "text-muted-foreground"}`} title={folder ?? undefined}>
            {folder ?? uiT("まだ選ばれていません")}
          </p>
          <Button variant={folder ? "outline" : "default"} size="sm" className="shrink-0" onClick={() => void choose()} disabled={busy}>
            {folder ? uiT("変更…") : uiT("選ぶ…")}
          </Button>
        </div>
        {!folder && <p className="text-xs text-muted-foreground">{uiT("members.md と partners/ が入っているフォルダを選んでください。")}</p>}
      </div>

      {loading && <p className="flex items-center text-sm text-muted-foreground" role="status"><Loader2 className="mr-2 size-4 animate-spin" />{uiT("名簿を読み込んでいます…")}</p>}
      {loadError && <Notice role="alert">{failureMessage(loadError)}</Notice>}
      {failed && !changed && <Notice role="alert">{failureMessage(failed)}</Notice>}

      {bundles.length > 0 && (
        <>
          <ul className="max-h-[45vh] space-y-2 overflow-y-auto rounded-md border p-2" aria-label={uiT("取り込む人")}>
            {bundles.map((bundle) => (
              // 読み直したら、畳み方を選択に合わせて作り直す
              <BundleRows key={`${revision}:${bundle.unit}`} bundle={bundle} selected={selected} onToggle={toggle} disabled={busy} />
            ))}
          </ul>
          {missing.length > 0 && (
            <Notice role="status">
              {uiT("前回取り込んだのに、名簿に見つからないもの: {{items}}。取り込み直すと team.md から消えます。", {
                items: missing.map((item) => (item.name ? `${item.name}（${item.unit}）` : item.unit)).join("、"),
              })}
            </Notice>
          )}
          {status === "empty" && <p className="text-sm text-muted-foreground" role="status">{uiT("取り込む人を 1 人以上選んでください。")}</p>}
          {status === "same" && <p className="text-sm text-emerald-700 dark:text-emerald-400" role="status">{uiT("案件の team.md は名簿と同じです。")}</p>}
          {status === "differs" && <p className="text-sm font-medium text-destructive" role="status">{uiT("案件の team.md は名簿と違います。")}</p>}
          {status === "absent" && <p className="text-sm text-muted-foreground" role="status">{uiT("取り込むと 0_KeyContext/team.md ができ、犬が会話の最初から読みます。")}</p>}
          <div className="flex flex-wrap items-center justify-between gap-2">
            {exists
              ? <Button variant="ghost" size="sm" onClick={() => setPreviewing(true)}>{uiT("team.md を開く")}</Button>
              : <span />}
            <Button size="sm" disabled={!canImport} onClick={() => (exists ? setConfirming(true) : void run(false))}>
              {busy && <Loader2 className="mr-2 size-4 animate-spin" />}
              {exists ? uiT("取り込み直す") : uiT("取り込む")}
            </Button>
          </div>
        </>
      )}
      {outcome && <p className="text-sm" role="status">{outcome}</p>}
      {importError && <Notice role="alert">{importError}</Notice>}

      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{uiT("team.md を置き換えますか？")}</AlertDialogTitle>
            <AlertDialogDescription>
              {uiT("「{{name}}」の 0_KeyContext/team.md を、名簿の今の内容で置き換えます。案件側で直した内容は消えます。", { name: projectName })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{uiT("キャンセル")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => void run(true)}>{uiT("置き換える")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      {previewing && (
        <MarkdownPreviewDialog projectDir={projectDir} relPath={TEAM_FILE} open onOpenChange={setPreviewing} readOnly
          reloadKey={revision} source="roster-import" />
      )}
    </div>
  )
}

/**
 * 中央ヘッダーから、選択中の案件へ名簿を取り込むダイアログ。中身は閉じると捨てるので、開くたびに
 * 名簿を読み直し、別の案件の一覧や結果を持ち越さない。
 */
export function RosterImportDialog({ projectDir, projectName, children }: { projectDir: string; projectName: string; children: ReactNode }) {
  useUiTranslation()
  return (
    <Dialog>
      <DialogTrigger asChild>{children}</DialogTrigger>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{uiT("名簿を取り込む")}</DialogTitle>
          <DialogDescription>{uiT("「{{name}}」へ、チームの名簿から選んだ人を取り込みます。", { name: projectName })}</DialogDescription>
        </DialogHeader>
        <RosterImportForm projectDir={projectDir} projectName={projectName} />
      </DialogContent>
    </Dialog>
  )
}
