import { HomeDisclosure } from "./home-disclosure"
import { readProjectFileForEdit, type EditRead } from "@/lib/project-files"
import { REPO_ROOT } from "@/lib/repoRoot"
import { ClipboardCheck, RefreshCw, Wrench } from "lucide-react"
import { SkillLaunchButton } from "@/components/ai-agent/skill-launch-button"
import { useEffect, useState, type ReactNode } from "react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useDobermanChat, type DobermanLastPatrol, type DobermanPendingRequest } from "@/hooks/useDobermanChat"
import { useDobermanSituation, type DobermanProposalNote } from "@/hooks/use-doberman-view"
import {
  runDobermanMaintenanceInitPlan, runDobermanRebuildIndexes, indexRebuildFailed, type DobermanIndexRebuild, type DobermanMaintenanceInitReport, hasFailures, targetProblem, type DobermanSniffMaintenance, type DobermanBrokenLink, type DobermanDuplicateId, type DobermanMismatchedTag,
  type DobermanPatrolRun, type DobermanPatrolTargetRun, type DobermanSniffTarget, type DobermanTagProblems,
} from "@/lib/doberman"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { StatusNote } from "@/components/ai-agent/status-note"
import { ThinkingIndicator } from "@/components/ai-agent/thinking-indicator"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { DobermanMaintenanceInitDialog } from "@/components/ai-agent/doberman-maintenance-init-dialog"

// ホームを利用者のやりたいこと 4 つ（鍵となる文脈を最新にする・フォルダを整える・索引を作る・容量を空ける）に分け、
// 返事待ちをその上に出す（Issue #329）。議事録・作業・データの状況は対象 1 行にまとめる。閉じた行は直近の一括整備の
// 記録だけで出し、整理ルールと索引は開いたときに読む（#237・#321）。実行の寿命は DobermanChatProvider が持つ。
// 対象を足すときは TARGET_ROWS と RETAG に 1 行ずつ足す。

/** 端末のローカル時刻の年月日と時分（#225）。表示言語によらず 2026/12/15 10:05 の形にする。直近の一括整備の開始日時に使う（#248）。 */
const LOCAL_DATE_FORMAT = new Intl.DateTimeFormat("ja-JP", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
const localDate = (at: string) => LOCAL_DATE_FORMAT.format(new Date(at))

/** 対象ごとの行。表示名は描画のたびに引く（言語の切り替えに追随する）。 */
const TARGET_ROWS: { target: DobermanSniffTarget; label: () => string }[] = [
  { target: "minutes", label: () => uiT("議事録") },
  { target: "work", label: () => uiT("作業") },
  { target: "data", label: () => uiT("データ") },
]

/**
 * 理由の名前を説明にする。語彙はタグの補完（`minutes_tags.py`・`work_tags.py`・`data_tags.py`）と
 * 移動（`minutes_bury.py`・`work_bury.py`・MAINTENANCE.md による振り分けの `bury.py`）の CLI が正本。
 * 対応の無い名前はそのまま出す。
 */
function reasonText(reason: string): string {
  switch (reason) {
    // タグの補完
    case "call_failed": return uiT("LLM の呼び出しに失敗しました")
    case "timeout": return uiT("応答が無かったため、時間切れで打ち切りました")
    case "invalid_output": return uiT("LLM の応答が決まりに合いませんでした")
    case "compose_failed": return uiT("タグを組み立てられませんでした")
    case "verify_mismatch": return uiT("書き込んだ内容を確かめられませんでした")
    case "write_failed": return uiT("書き込めませんでした")
    case "unexpected_error": return uiT("想定外のエラーが起きました")
    case "changed": return uiT("処理の途中で議事録が書き換わったため、今回は見送りました")
    case "data_changed": return uiT("実行中にデータが変わったため、今回は見送りました")
    case "metadata_exists": return uiT("同じ内容のタグが実行中に作られました")
    case "metadata_changed": return uiT("実行中にタグが書き換えられたため、今回は見送りました")
    case "tag_changed": return uiT("実行中に TAG.md が書き換えられたため、今回は見送りました")
    case "too_large": return uiT("資料が大きすぎるため、LLM には渡しませんでした")
    case "continues_not_in_list": return uiT("前の作業として、候補に無い名前が返りました")
    // 移動
    case "undated": return uiT("ファイル名に日付がありません")
    case "not_minutes": return uiT("議事録ではありません")
    case "future_date": return uiT("日付が今月より後です")
    case "user_folder": return uiT("月別フォルダではありません")
    case "linked_entry": return uiT("リンクです（たどりません）")
    case "linked_destination": return uiT("移動先がリンクのフォルダです")
    case "date_mismatch": return uiT("フォルダの月と日付が合いません")
    case "duplicate_name": return uiT("同じ名前の議事録が他にもあります")
    case "correction_in_flight": return uiT("修正の途中です")
    case "session_busy": return uiT("会議の後処理の途中です")
    case "session_lock_unavailable": return uiT("会議の後処理の途中かどうかを確かめられません")
    case "still_changing": return uiT("書き込みの途中です")
    case "destination_exists": return uiT("移動先に同じ名前のものがあります")
    case "folder_left_after_merge": return uiT("中身を移したので、空のフォルダが残っています")
    // 作業の移動（#3308）
    case "reserved_name": return uiT("_ で始まる名前です")
    case "not_work": return uiT("作業フォルダではありません")
    case "path_too_long": return uiT("移した先で TAG.md のパスが長すぎます")
    case "unreadable": return uiT("フォルダの中を読めません")
    // MAINTENANCE.md のフォルダへの振り分け（#3393）
    case "undecided": return uiT("どのフォルダにも当てはまらないと判断しました")
    case "awaiting_judgement": return uiT("保存先のフォルダがまだ決まっていません")
    case "awaiting_metadata": return uiT("まだ中身を調べていないので、移す先を決めていません")
    case "current_day": return uiT("今日の作業です（書き込みの途中かもしれないので、明日以降に振り分けます）")
    case "invalid_name": return uiT("名前に制御文字を含みます")
    default: return reason
  }
}

const INDEX_ROWS = [...TARGET_ROWS, { target: "routine", label: () => uiT("ルーチン") }]
  .map(({ target, label }) => ({ target, label, path: `.doggies/index/${target}/ALL_INDEX.md` }))

function IndexList({ projectDir }: { projectDir: string }) {
  const [pages, setPages] = useState<Record<string, EditRead | null>>({})
  const [open, setOpen] = useState<{ path: string; text: string } | null>(null)
  useEffect(() => {
    let cancelled = false
    for (const { path } of INDEX_ROWS) {
      const put = (value: EditRead | null) => {
        if (!cancelled) setPages(prev => ({ ...prev, [path]: value }))
      }
      readProjectFileForEdit(projectDir, path).then(put, () => put(null))
    }
    return () => { cancelled = true }
  }, [projectDir])
  const values = Object.values(pages)
  if (values.length === INDEX_ROWS.length && values.every(page => page?.status === "missing")) return <p role="status">{uiT("索引はありません")}</p>
  return <>
    {values.length < INDEX_ROWS.length && <p role="status">{uiT("読み込み中…")}</p>}
    <ul>{INDEX_ROWS.map(({ target, label, path }) => {
      const page = pages[path]
      if (page === undefined || page?.status === "missing") return null
      return <li key={target} aria-label={label()} className="flex items-center gap-2 text-sm">
        {label()}
        {page === null ? <span role="alert">{uiT("索引を読み込めませんでした")}</span> :
          <Button variant="link" size="sm" onClick={() => setOpen({ path, text: page.text })}>{uiT("索引を開く")}</Button>}
      </li>
    })}</ul>
    {open && <MarkdownPreviewDialog projectDir={projectDir} relPath={open.path} content={open.text} open onOpenChange={next => { if (!next) setOpen(null) }} readOnly source="document-card" />}
  </>
}

/**
 * MAINTENANCE.md の読み方の共通の理由（CLI の `domain/doberman/definition.py` の `read_document`。整備定義そのものは
 * Issue #90 から読まない）。対応の無い名前はそのまま出す。
 */
function documentReasonText(reason: string | null, keyword: string | null): string {
  if (reason === "schema") {
    switch (keyword) {
      case "type": return uiT("値の形が違います")
      case "maxItems": return uiT("数が上限を超えています")
      case "minItems": return uiT("数が足りません")
      case "maxLength": return uiT("長すぎます")
      case "minLength": return uiT("空です")
      default: return keyword ?? reason
    }
  }
  switch (reason) {
    case "too_large": return uiT("ファイルが大きすぎます")
    case "not_utf8": return uiT("UTF-8 で書かれていません")
    case "no_frontmatter": return uiT("先頭に --- で始まる frontmatter がありません")
    case "unterminated": return uiT("frontmatter の閉じの --- がありません")
    case "invalid_yaml": return uiT("frontmatter を YAML として読めません")
    case "yaml_alias": return uiT("YAML のアンカー & とエイリアス * は使えません")
    case "not_mapping": return uiT("frontmatter が「キー: 値」の形ではありません")
    case "not_one_line": return uiT("1 行で書いてください。改行・制御文字は使えません")
    case "blank": return uiT("空です")
    case "criteria_too_large": return uiT("判断基準の本文が長すぎます")
    case "unsafe_entry": return uiT("リンク・ハードリンクなど、普通のファイルではありません")
    case "unreadable": return uiT("ファイルを読めません")
    default: return reason ?? ""
  }
}

/**
 * 形式の違うタグの理由（CLI の `tags.REASON_TEXT` の後半が正本。`domain/common/object_types.py` の check_object、
 * `domain/common/tags.py` の read_tag、`domain/doberman/tag.py` の read）。移動・補完の理由の `reasonText` とは
 * 同じ名前でも意味が違う（too_large は TAG.md の大きさ）ので分ける。対応の無い名前は、名前を出さずに汎用の文にする。
 */
function mismatchReasonText(reason: string): string {
  switch (reason) {
    case "not_utf8": return uiT("UTF-8 で読めません")
    case "no_tag": return uiT("先頭に --- で囲んだタグがありません")
    case "too_large": return uiT("TAG.md が大きすぎます（256 KiB まで）")
    case "invalid_frontmatter": return uiT("先頭の --- が閉じていないか、「名前: 値」の行の形ではありません")
    case "invalid_yaml": return uiT("タグを YAML として読めません")
    case "not_mapping": return uiT("タグが「名前: 値」の形ではありません")
    case "yaml_alias": return uiT("YAML のアンカー・エイリアスは使えません")
    case "duplicate_key": return uiT("同じキーが 2 回あります")
    case "unknown_key": return uiT("今のタグに無い項目があります")
    case "unknown_type": return uiT("型の定義に無い型です")
    case "missing_id": return uiT("ID がありません")
    case "bad_id": return uiT("ID の形が違います")
    case "id_type_mismatch": return uiT("ID の種類がこの対象と合いません")
    case "target_type_mismatch": return uiT("指す先の ID の種類が合いません")
    case "not_text": return uiT("1 行の文字ではない値があります")
    case "not_list": return uiT("一覧であるべき値が一覧ではありません")
    case "not_one_line": return uiT("改行や制御文字を含む値があります")
    case "blank": return uiT("空白だけの値があります")
    case "too_long": return uiT("長すぎる値があります")
    case "too_many": return uiT("一覧の件数が多すぎます")
    case "not_datetime": return uiT("日時の形が違う値があります")
    default: return uiT("タグの形が今の決まりに合いません")
  }
}

/** 指す先の無い参照の Property（ID を値に持つもの、`core/object_types.yaml`）。対応の無い名前は汎用の文にする。 */
function linkFieldText(field: string): string {
  switch (field) {
    case "previous_work": return uiT("前の作業")
    case "routine": return uiT("使ったルーチン")
    default: return uiT("参照")
  }
}

/**
 * MAINTENANCE.md が拒否されているので整備しない旨。原因と修正方法、該当箇所を案内する。
 */
function RejectedNote({ title, path, reason, location, fix }: { title: string; path: string; reason: string; location: string | null; fix: string }) {
  return (
    <StatusNote tone="error" role="alert">
      <span className="block">{title}</span>
      <span className="block">{uiT("{{path}}（{{reason}}）", { path, reason })}</span>
      {location && <span className="block">{uiT("場所: {{location}}", { location })}</span>}
      <span className="block">{fix}</span>
    </StatusNote>
  )
}

/**
 * MAINTENANCE.md を使えない理由（#3393）。名前は CLI の `domain/doberman/maintenance.py` が正本で、読み方の共通の
 * 理由（大きさ・YAML など）は `documentReasonText` を使う。schema のときは、どの決まりに合わないか（keyword）で説明する。
 */
function maintenanceReasonText({ reason, keyword, reserved_folder_name }: DobermanSniffMaintenance): string {
  if (reason === "schema") {
    switch (keyword) {
      case "additionalProperties": return uiT("書けないキーがあります。書けるのは organize・folders と、フォルダの name・description だけです")
      case "required": return uiT("必要なキーがありません（フォルダの name・description）")
      case "minProperties": return uiT("organize か folders のどちらかを書いてください")
      case "enum": return uiT("organize に書けるのは month だけです")
      case "maxItems": return uiT("フォルダの数が上限（20 件）を超えています")
      case "minItems": return uiT("フォルダが 1 つもありません")
      case "maxLength": return uiT("長すぎます（名前は 60 字、説明は 200 字まで）")
      default: return documentReasonText(reason, keyword)
    }
  }
  switch (reason) {
    case "invalid_folder_name": return uiT("フォルダの名前に使えない文字があります。区切り文字・Windows で使えない文字・改行、「.」「..」、末尾のドットと空白は使えません")
    case "reserved_folder": return reserved_folder_name
      ? uiT("「{{name}}」は予約された名前なので、保存先に指定できません。", { name: reserved_folder_name })
      : uiT("本体が使う名前です。ドット・_ で始まる名前、4 桁・6 桁の数字、Routine・ChatAttachments・MAINTENANCE.md・TAG.md、Windows の装置名は使えません")
    case "duplicate_folder": return uiT("大文字と小文字だけが違う名前を含め、同じ名前のフォルダが 2 つあります")
    case "ambiguous_name": return uiT("大文字と小文字だけが違う名前の MAINTENANCE.md が 2 つあります。1 つにしてください")
    case "duplicate_location": return uiT("同じ対象の MAINTENANCE.md が .doggies/maintenance/ の下と対象フォルダの直下の 2 か所にあります。どちらか 1 つにしてください")
    case "unsafe_entry": return uiT("リンク・フォルダなど、普通のファイルではありません")
    default: return documentReasonText(reason, keyword)
  }
}

/**
 * MAINTENANCE.md が拒否されていれば、その通知（patrol はその対象で何もしない）。
 * 有効な整理ルールに合うフォルダがない項目は、個別の判断結果（undecided）として扱い、整備は続ける。
 */
function rejectionOf(maintenance: DobermanSniffMaintenance | undefined): ReactNode {
  if (maintenance?.outcome === "rejected") return <RejectedNote title={uiT("整理ルール（MAINTENANCE.md）を使えないため、この対象を整備できません。")}
    path={maintenance.path} reason={maintenanceReasonText(maintenance)} location={maintenance.location}
    fix={maintenance.reason === "reserved_folder"
      ? uiT("別のフォルダ名は、「フォルダを整える」の「フォルダの整理のしかたを決める」からドーベルマンに相談できます。")
      : uiT("MAINTENANCE.md を直してから、パネルを開き直してください。")} />
  return null
}

/** 整備では直らない物の、種類ごとの件数の見出し（無い種類は null）。閉じた行と開いた中身で同じ文を使う。 */
function tagProblemTitles(counts: DobermanTagProblems) {
  const duplicates = counts.duplicates_total ?? 0
  const broken = counts.broken_links_total ?? 0
  return {
    mismatched: counts.mismatched > 0 ? uiT("形式の違うタグ {{count}} 件（索引に載っていません）", { count: counts.mismatched }) : null,
    unreadable: counts.unreadable > 0 ? uiT("タグを読めないもの {{count}} 件", { count: counts.unreadable }) : null,
    duplicates: duplicates > 0 ? uiT("同じ ID のタグが複数あり、どれが元か決められないもの {{count}} 組（どれも書き換えません）", { count: duplicates }) : null,
    broken: broken > 0 ? uiT("指す先が見つからない参照 {{count}} 件", { count: broken }) : null,
  }
}

/** 場所の一覧と、出しきれなかった件数（CLI は一覧を先頭 20 件までにし、総数を別に返す）。 */
function ProblemList({ items, total }: { items: { key: string; text: string }[]; total: number }) {
  return (
    <ul className="list-disc space-y-0.5 pl-5">
      {items.map(item => <li key={item.key}>{item.text}</li>)}
      {total > items.length && <li>{uiT("ほか {{count}} 件", { count: total - items.length })}</li>}
    </ul>
  )
}

/**
 * 機械では直せない問題の 1 種類（Issue #115）。件数の見出し、直し方（あれば）、場所の一覧（あれば）の順に出す。
 * 一覧は長いパスが並ぶので、閉じた状態を既定にして、見たいときだけ開く。
 */
function Problem({ title, fix, children }: { title: string; fix?: string; children?: ReactNode }) {
  return (
    <div>
      <p className="text-destructive">{title}</p>
      {fix && <p>{fix}</p>}
      {children && <HomeDisclosure label={uiT("場所を見る")}>{children}</HomeDisclosure>}
    </div>
  )
}

/**
 * 形式の違うタグの場所と理由。届いた一覧の全件が同じ理由なら、理由は一覧の上に 1 回だけ書き、行は場所だけにする。
 * 違うときは行ごとに理由を添える（理由の文が括弧を持つので、括弧では包まない）。
 */
function MismatchedList({ items, total }: { items: DobermanMismatchedTag[]; total: number }) {
  const rows = items.map(item => ({ path: item.path, reason: item.reasons.map(mismatchReasonText).join(uiT("、")) }))
  const shared = rows.every(row => row.reason === rows[0].reason) ? rows[0].reason : null
  return <>
    {shared !== null && <p>{uiT("理由: {{reason}}", { reason: shared })}</p>}
    <ProblemList total={total} items={rows.map(row => ({ key: row.path, text: shared !== null ? row.path : `${row.path}: ${row.reason}` }))} />
  </>
}

/**
 * 対象ごとの欄の 3 段目。整備では直らない物（Issue #94・#115）。形式の違うタグは書き換えないので、どこを直すか消せば
 * 付け直すか（retag、対象ごと）を見出しのすぐ下に添える。決められない重複・切れた参照は場所だけを出す（直す操作は
 * 画面に置かない）。タグを読めない物は、CLI が場所を返さないので件数だけ。理由と Property は名前を出さず説明に直す。
 */
function TagProblems({ counts, titles, retag }: { counts: DobermanTagProblems; titles: ReturnType<typeof tagProblemTitles>; retag: string }) {
  const mismatched: DobermanMismatchedTag[] = counts.mismatched_items ?? []
  const duplicates: DobermanDuplicateId[] = counts.duplicates ?? []
  const broken: DobermanBrokenLink[] = counts.broken_links ?? []
  const duplicateTotal = counts.duplicates_total ?? 0
  const brokenTotal = counts.broken_links_total ?? 0
  return <>
    {titles.mismatched && <Problem title={titles.mismatched} fix={retag}>
      {mismatched.length > 0 && <MismatchedList items={mismatched} total={counts.mismatched} />}
    </Problem>}
    {titles.unreadable && <Problem title={titles.unreadable} />}
    {titles.duplicates && <Problem title={titles.duplicates}>
      {duplicates.length > 0 && <ProblemList total={duplicateTotal} items={duplicates.map(item => ({ key: item.id, text: item.paths.join(uiT("、")) }))} />}
    </Problem>}
    {titles.broken && <Problem title={titles.broken}>
      {broken.length > 0 && <ProblemList total={brokenTotal} items={broken.map(item => ({ key: `${item.path}:${item.field}`,
        text: uiT("{{path}} の{{field}}", { path: item.path, field: linkFieldText(item.field) }) }))} />}
    </Problem>}
  </>
}

/**
 * 対象 1 つの整理ルールの状況と「標準のルールを置く」（#9）。行を開いたときに、その対象だけを調べる（#321）。
 */
function RuleLine({ projectDir, target, label }: { projectDir: string; target: DobermanSniffTarget; label: string }) {
  const [plan, setPlan] = useState<DobermanMaintenanceInitReport | null>()
  const [placing, setPlacing] = useState(false)
  const [revision, setRevision] = useState(0)
  const [applied, setApplied] = useState(false)
  useEffect(() => {
    let cancelled = false
    runDobermanMaintenanceInitPlan({ repoRoot: REPO_ROOT, projectDir, targets: [target] }).then(
      report => { if (!cancelled) setPlan(report) },
      () => { if (!cancelled) setPlan(null) },
    )
    return () => { cancelled = true }
  }, [projectDir, target, revision])
  if (plan === undefined) return <p role="status">{uiT("読み込み中…")}</p>
  if (!plan || plan.reason) return <p role="alert">{uiT("整理ルールを読み込めませんでした")}</p>
  const skipped = plan.skipped.find(item => item.reason !== "missing_target")
  if (plan.planned.length > 0) return <>
    <p role="status">{uiT("整理ルールがありません: {{targets}}", { targets: label })} <Button size="sm" variant="link" className="h-auto p-0" onClick={() => setPlacing(true)}>{uiT("標準のルールを置く")}</Button></p>
    {placing && <DobermanMaintenanceInitDialog projectDir={projectDir} targets={[target]} onApplied={() => setApplied(true)}
      onClose={() => {
        setPlacing(false)
        if (applied) {
          setApplied(false)
          setPlan(undefined)
          setRevision(n => n + 1)
        }
      }} />}
  </>
  if (!skipped) return <p role="status">{uiT("整理ルールの対象はありません")}</p>
  if (skipped.reason === "exists") return <p><span className="text-muted-foreground">{uiT("整理ルール")}</span> {uiT("設定済み")}</p>
  return rejectionOf(skipped.maintenance) ?? <p role="alert">{uiT("整理ルールを読み込めませんでした")}</p>
}

/** 形の違うタグの直し方（対象ごと）。 */
const RETAG: Record<DobermanSniffTarget, () => string> = {
  minutes: () => uiT("議事録の先頭のタグ（--- で囲んだ部分）を直すか消すと、次の整備で付け直します。"),
  work: () => uiT("作業フォルダの TAG.md を直すか消すと、次の整備で付け直します。"),
  data: () => uiT("データのフォルダの TAG.md を直すか消すと、次の整備で付け直します。"),
}

/** 開いたときの会話の合意の仕方（#3735）。何をすると基本文脈が書き換わるかを、提案ごとに見せる。 */
function ConsentNote({ consent }: { consent: 'apply' | 'reply' }) {
  return <p className="text-xs text-muted-foreground">{consent === 'apply' ? uiT("「反映して」と返すと、この案のとおりに書き換えます") : uiT("返事をすると、ドーベルマンが合意した分だけ書き換えます")}</p>
}

/** 「提案を見送る」の結果のうち、見送れなかったときにカードへ出す文言（Issue #120）。表示は最新の台帳に取り直す。 */
function dismissNote(outcome: 'revision_mismatch' | 'not_pending' | 'busy'): string {
  switch (outcome) {
    case 'revision_mismatch': return uiT("提案の内容が変わりました。最新の提案を確認してください。")
    case 'not_pending': return uiT("この提案はもう返事待ちではありません。表示を更新しました。")
    case 'busy': return uiT("ドーベルマンが提案を作成・修正中です。終わってからもう一度お試しください。")
  }
}

/** 台帳の対象の状態の説明（#235。語彙は CLI の `patrol_all.py` の `_fresh`・`_finish` が正本）。 */
function targetStateText(entry: DobermanPatrolTargetRun): string {
  switch (entry.state) {
    case "done": return hasFailures(entry) ? uiT("一部を整備できませんでした") : uiT("完了")
    case "left": return uiT("残りがあります")
    case "rejected": return uiT("整理ルールを使えないため、整備しませんでした")
    case "halted": return uiT("途中で止まりました")
    case "pending": return uiT("始める前に終わりました")
    case "running": return uiT("整備中のまま、終わりの記録がありません")
    default: return entry.state
  }
}

/** 対象の理由（台帳の `targets.*.reason`）。台帳に無ければ推測しない（呼び出し側が「記録されていません」とする）。 */
function targetReasonText(reason: string): string {
  return reason === "tried_this_run" ? uiT("今回調べられる分は調べ終えましたが、残りがあります") : reasonText(reason)
}

/** 実行全体の理由（台帳の `last.reason`）。failures_left は失敗が残った対象があること。ほかは止まった理由の名前。 */
function runReasonText(reason: string): string {
  switch (reason) {
    case "failures_left": return uiT("整備できなかったものが残りました")
    case "user_stop": return uiT("利用者が停止しました")
    default: return reasonText(reason)
  }
}

/**
 * 問題のあった対象の詳細（#235）。記録された理由・失敗件数・残り件数と、次にできること。失敗件数は呼び出しの集計で
 * ファイル数や今の未整備の件数ではない。残りの null（数えていない）は 0 と別に「記録されていません」とする。
 */
function TargetDetail({ entry }: { entry: DobermanPatrolTargetRun }) {
  const next = entry.state === "rejected" ? uiT("整理ルール（MAINTENANCE.md）を直してから、「今すぐ整備する」を押してください。")
    : uiT("「今すぐ整備する」を押すと、続きから整備します。")
  return (
    <>
      <p>{entry.reason ? uiT("理由: {{reason}}", { reason: targetReasonText(entry.reason) }) : uiT("理由は記録されていません")}</p>
      {hasFailures(entry) && <p>{uiT("記録上の失敗: {{count}} 件（処理の回数で、ファイルの数とは限りません）", { count: entry.failed })}</p>}
      {typeof entry.remaining === "number" && entry.remaining > 0 && <p>{uiT("記録上の残り: {{count}} 件", { count: entry.remaining })}</p>}
      {entry.remaining === null && entry.state !== "done" && <p>{uiT("残りの件数は記録されていません")}</p>}
      <p className="text-muted-foreground">{next}</p>
    </>
  )
}

/** 実行全体の終わり方。完了は対象の行が示すので出さない。running は実行中でない（画面が動かしていない）ときだけ届く。 */
function runOutcomeNote(run: DobermanPatrolRun): { tone: "muted" | "error"; text: string } | null {
  const reason = run.reason ? runReasonText(run.reason) : uiT("理由は記録されていません")
  switch (run.outcome) {
    case "done": return null
    case "stopped_by_user": return { tone: "muted", text: uiT("この回は利用者が停止しました。整備済みの分は残ります。") }
    case "unfinished": return { tone: "error", text: uiT("この回は最後まで終えられませんでした（{{reason}}）。", { reason }) }
    case "running": return { tone: "error", text: uiT("この回は終わりの記録がありません。整備中か、途中で終わった可能性があります。") }
    default: return { tone: "error", text: uiT("この回の終わり方を読めませんでした（{{outcome}}）。", { outcome: String(run.outcome) }) }
  }
}

/** 直近の一括整備の開始日時（端末のローカル時刻）と自動・手動（#235）。 */
function lastRunText(run: DobermanPatrolRun): string {
  const at = run.started_at ? localDate(run.started_at) : uiT("日時不明")
  const trigger = run.trigger === "auto" ? uiT("自動") : run.trigger === "manual" ? uiT("手動") : null
  return trigger ? uiT("最終実行: {{at}}（{{trigger}}）", { at, trigger }) : uiT("最終実行: {{at}}", { at })
}

/**
 * 対象 1 行（Issue #329）。閉じた行の右端は直近の一括整備の記録（#235）だけで出し、いまの件数は数え直さない（#237）。
 * 記録に無い対象は「対象外」とし、別の回の結果で埋めない。結果は実行時点の記録で、今もすべて整備済みとは言わない。
 * 開くと整理ルール（開いたときに読む）・最終実行・記録された理由・整備では直らない物を出す。
 * run は見せてよい記録だけを受け取る（整備中・確認中は呼び出し側が渡さない）。
 */
function TargetRow({ projectDir, target, label, run }: { projectDir: string; target: DobermanSniffTarget; label: string; run: DobermanPatrolRun | null | undefined }) {
  const entry = run?.targets[target]
  const problem = entry !== undefined && targetProblem(entry)
  const tagProblems = entry?.problems
  const titles = tagProblems && tagProblemTitles(tagProblems)
  const shown = titles ? Object.values(titles).filter(title => title !== null) : []
  const summary = run ? <>
    {entry ? <span className={problem ? "text-destructive" : undefined}>{targetStateText(entry)}</span> : uiT("この回は対象外")}
    {shown.map(title => <span key={title} className="block text-destructive">{title}</span>)}
  </> : undefined
  return <li aria-label={label}>
    <HomeDisclosure label={label} summary={summary}>
      <RuleLine projectDir={projectDir} target={target} label={label} />
      {run && <p className="text-muted-foreground">{lastRunText(run)}</p>}
      {entry && problem && <TargetDetail entry={entry} />}
      {tagProblems && titles && shown.length > 0 && <TagProblems counts={tagProblems} titles={titles} retag={RETAG[target]()} />}
    </HomeDisclosure>
  </li>
}

/** 整備しきれなかったことの 1 行。終わり方に問題が無くても、残り・失敗のある対象があれば名前を出す。 */
function runProblemNote(run: DobermanPatrolRun): { tone: "muted" | "error"; text: string } | null {
  const outcome = runOutcomeNote(run)
  if (outcome) return outcome
  const targets = TARGET_ROWS.filter(({ target }) => { const entry = run.targets[target]; return entry && targetProblem(entry) })
  return targets.length > 0 ? { tone: "error", text: uiT("整備しきれなかった対象があります: {{targets}}", { targets: targets.map(row => row.label()).join(" / ") }) } : null
}

/**
 * 直近の一括整備（#235）の補足。問題だけを 1 行で出し、対象ごとの内訳は対象の行に出す（#260・Issue #329）。終わりの記録なしで
 * 終わった今回の実行（停止・失敗）は、前回の記録を今回の結果として見せずに、その旨だけを出す。記録が空（null）は
 * 未実行とも完了とも言わず、問い合わせの失敗とは分けて出す。
 */
function LastPatrolNotes({ last }: { last: DobermanLastPatrol }) {
  const { run, failed, ended } = last
  const problem = run && runProblemNote(run)
  return <>
    {failed && <StatusNote tone="error" role="alert">{uiT("整備結果の取得に失敗しました（{{reason}}）。", { reason: failed })}</StatusNote>}
    {ended?.status === "stopped" && <StatusNote tone={ended.recorded === true ? "muted" : "error"} role={ended.recorded === true ? "status" : "alert"}>
      {ended.recorded === true ? uiT("停止しました。整備済みの分は残ります。対象ごとの結果は、次に案件を開いたときに表示します。")
        : ended.recorded === false ? uiT("停止の記録を確認できません。")
        : uiT("停止の記録に失敗しました。")}</StatusNote>}
    {ended?.status === "failed" && <StatusNote tone="error" role="alert">{uiT("整備が完了しませんでした（{{reason}}）。", { reason: ended.error })}</StatusNote>}
    {problem && <StatusNote tone={problem.tone} role={problem.tone === "error" ? "alert" : "status"}>{problem.text}</StatusNote>}
    {run === null && <StatusNote tone="muted" role="status">{uiT("整備記録を確認できません")}</StatusNote>}
  </>
}

/** 返事待ちの案を開くボタンの文言。 */
const openLabel = (kind: DobermanPendingRequest["kind"]) => kind === "proposal" ? uiT("提案を見る") : uiT("整理の提案を見る")

function PendingRequests({ projectDir }: { projectDir: string }) {
  const { autoPatrols, select, dismissProposal } = useDobermanChat()
  const { requests, dismissBlock } = useDobermanSituation(projectDir)
  // 見送れなかったときの知らせ（Issue #120）。
  const [dismissFailure, setDismissFailure] = useState<{ tone: "muted" | "error"; text: string } | null>(null)
  const onDismiss = () => {
    setDismissFailure(null)
    dismissProposal(projectDir).then(result => {
      if (result.outcome !== "dismissed") setDismissFailure({ tone: "muted", text: dismissNote(result.outcome) })
    }).catch((error: unknown) => {
      setDismissFailure({ tone: "error", text: uiT("提案を見送れませんでした: {{reason}}", { reason: error instanceof Error ? error.message : String(error) }) })
    })
  }
  const patrol = autoPatrols[projectDir]
  if (!requests.length) return null
  return <section className="space-y-2" aria-label={uiT("確認依頼")}>
    <h3 className="text-sm font-semibold text-destructive">{uiT("確認依頼")}</h3>
    {requests.map(({ kind, chatKey, consent }, i) => patrol
      ? <Button key={kind} variant="link" size="sm" className="flex h-auto p-0 text-xs" onClick={() => select(projectDir, chatKey)}>{openLabel(kind)}</Button>
      : <div key={kind} className="flex items-center justify-between gap-2">
        <ConsentNote consent={consent} />
        <div className="flex shrink-0 gap-1">
          {/* 見送れるのは更新案だけ（Issue #120）。 */}
          {kind === "proposal" && <Button size="sm" variant="ghost" disabled={dismissBlock !== undefined} onClick={onDismiss}>
            {dismissBlock === "dismissing" ? uiT("見送り中…") : uiT("提案を見送る")}</Button>}
          <Button size="sm" variant={i === 0 ? "default" : "ghost"} onClick={() => select(projectDir, chatKey)}>{openLabel(kind)}</Button>
        </div>
      </div>)}
    {!patrol && requests.some(({ kind }) => kind === "proposal") && dismissBlock === "working" && <StatusNote tone="muted" role="status">{dismissNote("busy")}</StatusNote>}
    {dismissFailure && <StatusNote tone={dismissFailure.tone} role={dismissFailure.tone === "error" ? "alert" : "status"}>{dismissFailure.text}</StatusNote>}
  </section>
}

function Patrol({ projectDir }: { projectDir: string }) {
  const { autoPatrols, lastPatrols, stopAutoPatrol, startManualPatrol } = useDobermanChat()
  const patrol = autoPatrols[projectDir]
  const last = lastPatrols[projectDir]
  const checking = last?.checking
  const stopping = patrol?.status === "stopping"
  return <section aria-label={uiT("整備")} className="space-y-1">
    {patrol ? <div className="flex items-center justify-between gap-2">
      <div className="flex items-center gap-1">
        <p role="status">{stopping ? uiT("停止中…") : uiT("整備中")}</p>
        <ThinkingIndicator startedAt={patrol.startedAt} />
      </div>
      {!stopping && <Button variant="ghost" size="sm" onClick={() => stopAutoPatrol(projectDir)}>{uiT("停止")}</Button>}
    </div> : <>
      <SkillLaunchButton icon={Wrench} className="min-h-9 gap-0 px-0 py-1" title={uiT("今すぐ整備する")}
        hint={uiT("AI が議事録・作業・データを整備します。整理ルールに沿ってファイルを移動する場合があります。")}
        disabled={checking} onClick={() => startManualPatrol(projectDir)} />
      {last && !checking && <LastPatrolNotes last={last} />}
      {checking ? <StatusNote tone="muted" role="status">{uiT("整備の状況を確認しています。終わると「今すぐ整備する」を押せます。")}</StatusNote>
        : last?.external && <StatusNote tone="muted" role="status">{uiT("ほかの整備が実行中のため、始めていません。終わってから、もう一度「今すぐ整備する」を押してください。")}</StatusNote>}
    </>}
  </section>
}

/** 提案の判定と作成の案内の文言（#260。どれを出すかは useDobermanSituation が決める）。 */
const PROPOSAL_NOTE: Record<DobermanProposalNote, () => string> = {
  tidying: () => uiT("整理の案を作成中…"),
  checking: () => uiT("議事録を確認中…"),
  baseline: () => uiT("次回から、追加・変更された議事録を確認します"),
  failed: () => uiT("議事録を確認できませんでした。「提案を確認する」で、もう一度確認できます。"),
  stopped: () => uiT("更新案の処理を停止しました。「提案を確認する」で、もう一度確認できます。"),
  not_started: () => uiT("ほかの提案の処理と重なり、更新案の作成を始められませんでした。「提案を確認する」で、もう一度確認できます。"),
  tidy_failed: () => uiT("整理の案を作成できませんでした。「提案を確認する」で、もう一度確認できます。"),
  tidy_stopped: () => uiT("整理の案の作成を停止しました。「提案を確認する」で、もう一度確認できます。"),
  none: () => uiT("更新提案はありません"),
}

/**
 * 手動の「今すぐ作り直す」（Issue #329）。LLM を使わず索引だけを作り直す。終わったら onDone で、開いている索引の一覧を読み直させる。
 * 書けなかった索引は名前と理由を出し、成功に丸めない。
 */
function IndexRebuild({ projectDir, disabled, onDone }: { projectDir: string; disabled: boolean; onDone: () => void }) {
  const [state, setState] = useState<{ status: "idle" | "running" } | { status: "done"; failed: DobermanIndexRebuild[] }>({ status: "idle" })
  const start = () => {
    setState({ status: "running" })
    void runDobermanRebuildIndexes({ repoRoot: REPO_ROOT, projectDir, targets: TARGET_ROWS.map(row => row.target) }).then(results => {
      setState({ status: "done", failed: results.filter(indexRebuildFailed) })
      onDone()
    })
  }
  return <>
    <SkillLaunchButton icon={RefreshCw} className="min-h-9 gap-0 px-0 py-1" title={uiT("今すぐ作り直す")}
      hint={uiT("索引を作り直します。ファイルは移動せず、AI も使いません。")}
      disabled={disabled || state.status === "running"} onClick={start} />
    {state.status === "running" && <StatusNote tone="muted" role="status">{uiT("索引を作り直し中…")}</StatusNote>}
    {state.status === "done" && (state.failed.length === 0
      ? <StatusNote tone="muted" role="status">{uiT("索引を作り直しました")}</StatusNote>
      : <StatusNote tone="error" role="alert">{uiT("作り直せなかった索引があります: {{items}}", {
        items: state.failed.map(item => `${INDEX_ROWS.find(row => row.target === item.target)!.label()}（${item.reason ?? item.outcome}）`).join(" / "),
      })}</StatusNote>)}
  </>
}

/** やりたいこと 1 つ分のセクション。見出しの下に、何のための場所かを 1 文で書く（Issue #329）。 */
function Job({ title, intro, children }: { title: string; intro: string; children: ReactNode }) {
  return <section aria-label={title} className="space-y-3">
    <header className="space-y-0.5 border-b pb-2">
      <h3 className="text-base font-semibold">{title}</h3>
      <p className="text-xs text-muted-foreground">{intro}</p>
    </header>
    {children}
  </section>
}

type HomeProps = {
  projectDir: string
  /** 鍵となる文脈の文書カードと字数。 */
  context?: ReactNode
  /** 記憶の入口。 */
  memory?: ReactNode
  organize?: ReactNode
  freeUp?: ReactNode
}

export function DobermanSniffSection({ projectDir, context, memory, organize, freeUp }: HomeProps) {
  useUiTranslation()
  const { autoPatrols, lastPatrols, startProposalCheck } = useDobermanChat()
  const { proposalNotes, canCheckProposals } = useDobermanSituation(projectDir)
  const [rebuilds, setRebuilds] = useState(0)
  const last = lastPatrols[projectDir]
  // 整備中・状況の確認中は、前の回の記録を今の状況として見せない（#235・#260）。
  const busy = !!autoPatrols[projectDir] || !!last?.checking
  const shownRun = busy ? undefined : last?.run
  return (
    <>
      <PendingRequests projectDir={projectDir} />
      <Job title={uiT("鍵となる文脈を最新にする")} intro={uiT("会話のたびに AI が最初に読む文書です。ここが古いと、どの犬の答えもずれます。")}>
        {context}
        <div className="space-y-1" aria-label={uiT("キーコンテクスト")}>
          <SkillLaunchButton icon={ClipboardCheck} className="min-h-9 gap-0 px-0 py-1" title={uiT("提案を確認する")}
            hint={uiT("AI が議事録から基本文脈の更新・整理が必要か確認します。資料は変更しません。")}
            disabled={!canCheckProposals} onClick={() => startProposalCheck(projectDir)} />
          {proposalNotes.map(note => <p key={note} role="status" className={cn("text-xs", note === "failed" || note === "tidy_failed" ? "text-destructive" : "text-muted-foreground")}>{PROPOSAL_NOTE[note]()}</p>)}
        </div>
        {memory}
      </Job>
      <Job title={uiT("フォルダを整える")} intro={uiT("議事録・作業・データを決まった場所にしまい、タグを補います。")}>
        <ul className="divide-y border-b">
          {TARGET_ROWS.map(({ target, label }) => <TargetRow key={target} projectDir={projectDir} target={target} label={label()} run={shownRun} />)}
        </ul>
        <Patrol projectDir={projectDir} />
        {organize}
      </Job>
      <Job title={uiT("索引を作る")} intro={uiT("どこに何があるかの一覧です。整備のたびにドーベルマンが作り直し、AI はここから資料を探します。")}>
        <HomeDisclosure label={uiT("索引を見る")} summary={INDEX_ROWS.map(row => row.label()).join(uiT("、"))}>
          <IndexList key={`${last?.run?.run_id}:${rebuilds}`} projectDir={projectDir} />
        </HomeDisclosure>
        <IndexRebuild projectDir={projectDir} disabled={busy} onDone={() => setRebuilds(n => n + 1)} />
      </Job>
      <Job title={uiT("容量を空ける")} intro={uiT("選んだものだけを削除します。最初は何も選ばれていません。")}>
        {freeUp}
      </Job>
    </>
  )
}
