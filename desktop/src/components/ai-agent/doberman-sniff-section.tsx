import { useState, type ReactNode } from "react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { pendingRequests, useDobermanChat, type DobermanLastPatrol, type DobermanManualPatrol, type DobermanPatrolCheck, type DobermanPatrolJob } from "@/hooks/useDobermanChat"
import {
  DOBERMAN_JUDGE_LIMIT, DOBERMAN_PATROL_LIMIT, DOBERMAN_PATROL_LIMITS, isCounted, type DobermanPatrolLimit,
  type DobermanDataSniffCounts, type DobermanDataPatrolResult, type DobermanMinutesSniffCounts, type DobermanMinutesPatrolResult,
  type DobermanMinutesStatus, type DobermanSniffBuryPlan, type DobermanSniffMaintenance, type DobermanBrokenLink,
  type DobermanDuplicateId, type DobermanMismatchedTag, type DobermanPatrolRun, type DobermanPatrolTargetRun,
  type DobermanSniffMoveReport, type DobermanSniffTarget, type DobermanWorkSniffCounts, type DobermanWorkPatrolResult,
} from "@/lib/doberman"
import { Button } from "@/components/ui/button"
import { StatusNote } from "@/components/ai-agent/status-note"
import { ThinkingIndicator } from "@/components/ai-agent/thinking-indicator"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { DobermanMaintenanceInitDialog } from "@/components/ai-agent/doberman-maintenance-init-dialog"

// 「整備」の欄（#3208・#3250）。直近の一括整備の結果（#235。台帳の記録で、未整備の件数の数え直しには依らない）と、
// 対象ごとの整備（`doberman patrol`）の入口・実行中・結果、整備では直らない物を出す。実行の寿命は DobermanChatProvider
// が持ち、この欄は表示と開始・停止の操作だけ（画面を閉じても実行は止まらない）。同じプロジェクトで走らせる整備は 1 本
// だけにする（LLM の呼び出しを並べすぎない、#3250）。
// 対象を足すときは TARGET_ROWS に 1 行と、view に案内・結果の描き方を足す。

/** 端末のローカル時刻の年月日と時分（#225）。表示言語によらず 2026/12/15 10:05 の形にする。 */
const CHECKED_FORMAT = new Intl.DateTimeFormat("ja-JP", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })
const checkedDate = (at: string) => CHECKED_FORMAT.format(new Date(at))

/**
 * 最終確認日時の行（#225）。変更の有無を最後に正常に確かめた日時で、整備の実行日時や件数を数えた時刻とは別。
 * 取得できなかったことは、同じ問い合わせが運ぶ直近の一括整備の欄（{@link LastPatrolNotes}）に出す（#235）。
 */
function PatrolCheckNote({ check }: { check: DobermanPatrolCheck }) {
  const known = check.checkedAt ? checkedDate(check.checkedAt) : check.checkedAt === null ? uiT("未確認") : undefined
  return known ? <p role="status" className="px-2 pb-2 text-xs text-muted-foreground">{uiT("最終確認: {{at}}", { at: known })}</p> : null
}

/** 対象ごとの行。表示名と停止の文は描画のたびに引く（言語の切り替えに追随する）。 */
const TARGET_ROWS: { target: DobermanSniffTarget; label: () => string; stopped: () => string }[] = [
  { target: "minutes", label: () => uiT("議事録"),
    stopped: () => uiT("停止しました。補完済みの議事録はそのまま残ります。もう一度押すと残りから続きます。") },
  { target: "work", label: () => uiT("作業"),
    stopped: () => uiT("停止しました。補ったタグはそのまま残ります。もう一度押すと残りから続きます。") },
  { target: "data", label: () => uiT("データ"),
    stopped: () => uiT("停止しました。作成済みのタグは残ります。もう一度押すと続きから進みます。") },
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

// 動かさないのが当たり前のもの（目次・隠しファイル・ルーチンの定義の置き場 3_Work/Routine/、#3380。
// MAINTENANCE.md そのもの・一覧にあるフォルダ・チャットの添付の置き場、#3393）。
// CLI の人向けの表示（`minutes_bury._QUIET`）と同じく 1 件ずつは出さない。
const QUIET_KEPT = new Set(["hidden", "routine_definitions", "maintenance_file", "listed_folder", "chat_attachments"])

type IndexOutcome = (DobermanMinutesPatrolResult | DobermanWorkPatrolResult | DobermanDataPatrolResult)["index"]["outcome"]
const INDEX_FAILED = new Set<IndexOutcome>(["write_failed", "refused_unmarked"])

function indexText(outcome: IndexOutcome): string | null {
  switch (outcome) {
    case "written": return uiT("目次を更新しました")
    case "unchanged": return uiT("目次は最新です")
    case "refused_unmarked": return uiT("doggies が作った目次ではないため、上書きしませんでした")
    case "write_failed": return uiT("目次を書き込めませんでした（元の内容は残っています）")
    default: return null
  }
}

/** 目次の書き込みの結果。開くのは行の「目次を開く」（`IndexPages`、#3608）で、結果の有無に依らない。 */
function IndexNote({ index }: { index: { outcome: IndexOutcome } }) {
  const note = indexText(index.outcome)
  return note ? <p className={INDEX_FAILED.has(index.outcome) ? "text-destructive" : undefined}>{note}</p> : null
}

/**
 * 目次の全ページを表示専用で開くボタン（#3608）。場所は CLI（`sniff --json` の `indexes`）が返した物を
 * そのまま使い、画面では組み立てない。2 枚以上なら、枚ごとに「（n/全体）」を添えて並べる。
 */
function IndexPages({ projectDir, label, pages }: { projectDir: string; label: string; pages: string[] }) {
  const [open, setOpen] = useState<string | null>(null)
  if (pages.length === 0) return null
  return (
    <div className="flex flex-wrap gap-x-3">
      {pages.map((page, i) => (
        <Button key={page} variant="link" size="sm" className="h-auto p-0 text-xs" onClick={() => setOpen(page)}>
          {pages.length > 1 ? uiT("{{label}}（{{page}}/{{total}}）", { label, page: i + 1, total: pages.length }) : label}
        </Button>
      ))}
      {open && <MarkdownPreviewDialog projectDir={projectDir} relPath={open} open onOpenChange={next => { if (!next) setOpen(null) }} readOnly source="document-card" />}
    </div>
  )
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
function rejectionOf(value: { maintenance?: DobermanSniffMaintenance }): ReactNode {
  const { maintenance } = value
  if (maintenance?.outcome === "rejected") return <RejectedNote title={uiT("整理ルール（MAINTENANCE.md）を使えないため、この対象を整備できません。")}
    path={maintenance.path} reason={maintenanceReasonText(maintenance)} location={maintenance.location}
    fix={maintenance.reason === "reserved_folder"
      ? uiT("別のフォルダ名は、おすすめ操作の「フォルダの整理のしかたを決める」からドーベルマンに相談できます。")
      : uiT("MAINTENANCE.md を直してから、パネルを開き直してください。")} />
  return null
}

function PathList({ items, describe = reasonText }: { items: { path: string; reason: string }[]; describe?: (reason: string) => string }) {
  if (items.length === 0) return null
  return (
    <ul className="list-disc space-y-0.5 pl-5">
      {items.map(item => <li key={item.path}>{uiT("{{path}}（{{reason}}）", { path: item.path, reason: describe(item.reason) })}</li>)}
    </ul>
  )
}

/** タグを書けなかったもの（失敗・見送り）と、その理由。 */
const problemsOf = (results: { path: string; outcome: string; reason: string | null }[] | undefined) =>
  (results ?? []).filter(item => item.outcome !== "written").map(item => ({ path: item.path, reason: item.reason ?? item.outcome }))

/** 押す前の「何が起きるか」と目次の作り直し。LLM を使う段があるかで、目次の文を変える。 */
function Plan({ children, llm }: { children: ReactNode; llm: boolean }) {
  return (
    <ul className="space-y-0.5 text-xs text-muted-foreground">
      {children}
      <li>{llm ? uiT("目次を作り直します。") : uiT("目次を作り直します（LLM は使いません）。")}</li>
    </ul>
  )
}

/**
 * 移動の段の結果（どの対象も同じ形）。移した件数・動かさなかったもの・移動できなかったもの。moved は日付の整理の
 * 文で、MAINTENANCE.md のフォルダへの振り分け（layout が maintenance、#3393）なら行き先と、一覧に無いフォルダの
 * 説明をそれに替える（CLI の `bury.REASON_TEXT` と同じ）。
 */
function MoveNotes({ bury, moved, data = false, kept: keptText, failed }: {
  bury: DobermanSniffMoveReport
  /** 日付の整理で移した件数の文。データは日付の整理が無いので渡さず、data にする。 */
  moved?: (count: number) => string
  /**
   * データ（`data_bury.py`）。一覧のフォルダへの移動と、当てはまらないものの 1 件ずつのフォルダへの移動を
   * 同じ報告に数えるので、行き先を MAINTENANCE.md のフォルダとは言わない。
   */
  data?: boolean
  kept: (count: number) => string
  failed: (count: number) => string
}) {
  const sorting = bury.layout === "maintenance"
  const describe = (reason: string) => {
    if (sorting && reason === "user_folder") return uiT("MAINTENANCE.md に無いフォルダです")
    // データでは、当てはまらないものも中身を調べれば自分のフォルダへ移る。
    if (data && reason === "undecided") return uiT("どのフォルダにも当てはまらないと判断しました。中身を調べたら、1 件ずつのフォルダへ移します")
    return reasonText(reason)
  }
  const kept = bury.kept.filter(item => !QUIET_KEPT.has(item.reason))
  const notMoved = bury.failed.map(item => ({ path: item.from, reason: item.reason }))
  const count = bury.moved.length
  return <>
    {count > 0 && <p>{data ? uiT("フォルダへ移動: {{count}} 件", { count })
      : sorting || !moved ? uiT("MAINTENANCE.md のフォルダへ移動: {{count}} 件", { count }) : moved(count)}</p>}
    {kept.length > 0 && <p>{keptText(kept.length)}</p>}
    <PathList items={kept} describe={describe} />
    {notMoved.length > 0 && <p className="text-destructive">{failed(notMoved.length)}</p>}
    <PathList items={notMoved} describe={describe} />
    {bury.unavailable && <p className="text-destructive">{uiT("移動の結果を読めませんでした")}</p>}
  </>
}

function MinutesResult({ result }: { result: DobermanMinutesPatrolResult }) {
  const { bury, tag, index } = result
  return <>
    {/* 押した後に MAINTENANCE.md が壊れた（数えた時点では使えた）ときも、黙って何もしないで終わらせない。 */}
    {rejectionOf(result)}
    <MoveNotes bury={bury} moved={count => uiT("月別フォルダへ移動: {{count}} 件", { count })}
      kept={count => uiT("動かさなかった議事録: {{count}} 件", { count })}
      failed={count => uiT("移動できなかった議事録: {{count}} 件（元の場所に残っています）", { count })} />
    {tag.outcome === "processed" && <p>{uiT("議事録のタグを補完: {{count}} 件（処理 {{processed}} 件）", { count: tag.written ?? 0, processed: tag.processed })}</p>}
    {tag.remaining > 0 && <p>{uiT("残り {{count}} 件。もう一度押すと続きから進みます。", { count: tag.remaining })}</p>}
    {tag.failed > 0 && <p className="text-destructive">{uiT("失敗: {{count}} 件", { count: tag.failed })}</p>}
    <PathList items={problemsOf(tag.results)} />
    <IndexNote index={index} />
  </>
}

function WorkResult({ result }: { result: DobermanWorkPatrolResult }) {
  const { tag, index } = result
  return <>
    {/* 押した後に MAINTENANCE.md が壊れた（数えた時点では使えた）ときも、黙って何もしないで終わらせない（#3255）。 */}
    {rejectionOf(result)}
    {/* 月・年のフォルダ（#3308）か MAINTENANCE.md のフォルダ（#3393）への移動。議事録の行と同じ形。 */}
    {result.bury && <MoveNotes bury={result.bury} moved={count => uiT("月・年のフォルダへ移動: {{count}} 件", { count })}
      kept={count => uiT("動かさなかった作業: {{count}} 件", { count })}
      failed={count => uiT("移動できなかった作業: {{count}} 件（元の場所に残っています）", { count })} />}
    {tag.outcome === "processed" && <p>{uiT("作業のタグを補完: {{count}} 件（処理 {{processed}} 件）", { count: tag.written, processed: tag.processed })}</p>}
    {tag.remaining > 0 && <p>{uiT("残りの作業 {{count}} 件。もう一度押すと続きから進みます。", { count: tag.remaining })}</p>}
    {tag.failed > 0 && <p className="text-destructive">{uiT("補えなかった作業: {{count}} 件", { count: tag.failed })}</p>}
    <PathList items={problemsOf(tag.results)} />
    <IndexNote index={index} />
  </>
}

function DataResult({ result }: { result: DobermanDataPatrolResult }) {
  const { tag, index } = result
  return <>
    {/* 押した後に MAINTENANCE.md が壊れた（数えた時点では使えた）ときも、黙って何もしないで終わらせない（#3255）。 */}
    {rejectionOf(result)}
    {/* MAINTENANCE.md のフォルダへの振り分け（#3393）。1 件ずつのフォルダへの移動（layout が folder）は今までどおり出さない。 */}
    {result.bury?.layout === "maintenance" && <MoveNotes bury={result.bury} data
      kept={count => uiT("動かさなかったデータ: {{count}} 件", { count })}
      failed={count => uiT("移動できなかったデータ: {{count}} 件（元の場所に残っています）", { count })} />}
    {/* タグはフォルダごとの TAG.md（#3501）。書いた数とLLM に聞いた回数を出す。 */}
    {tag.outcome === "processed" && <p>{uiT("タグを書いたフォルダ: {{count}} 件（LLM に聞いた回数 {{processed}} 回）", { count: tag.written, processed: tag.processed })}</p>}
    {tag.outcome === "nothing_to_do" && <p>{uiT("新しく調べるデータはありませんでした")}</p>}
    {tag.budget && <p>{uiT("1 回に調べる量の上限に達したので、ここで止めました。")}</p>}
    {tag.remaining > 0 && <p>{uiT("残り {{count}} 件。もう一度押すと続きから進みます。", { count: tag.remaining })}</p>}
    {tag.failed > 0 && <p className="text-destructive">{uiT("失敗: {{count}} 件", { count: tag.failed })}</p>}
    <PathList items={problemsOf(tag.results)} />
    <IndexNote index={index} />
  </>
}

/** 整備では直らない物を数える欄（Issue #94）。どの対象も同じ形。 */
type TagProblemCounts = Pick<DobermanMinutesSniffCounts, "mismatched" | "unreadable" | "mismatched_items" | "duplicates"
  | "duplicates_total" | "broken_links" | "broken_links_total">

const hasTagProblems = (counts: TagProblemCounts) =>
  counts.mismatched + counts.unreadable + (counts.duplicates_total ?? 0) + (counts.broken_links_total ?? 0) > 0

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
    <div className="mt-1">
      <p>{title}</p>
      {fix && <p>{fix}</p>}
      {children && <details>
        <summary className="cursor-pointer">{uiT("場所を見る")}</summary>
        {children}
      </details>}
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
function TagProblems({ counts, retag }: { counts: TagProblemCounts; retag: string }) {
  const mismatched: DobermanMismatchedTag[] = counts.mismatched_items ?? []
  const duplicates: DobermanDuplicateId[] = counts.duplicates ?? []
  const broken: DobermanBrokenLink[] = counts.broken_links ?? []
  const duplicateTotal = counts.duplicates_total ?? 0
  const brokenTotal = counts.broken_links_total ?? 0
  return <>
    {counts.mismatched > 0 && <Problem title={uiT("形式の違うタグ {{count}} 件（目次に載っていません）", { count: counts.mismatched })} fix={retag}>
      {mismatched.length > 0 && <MismatchedList items={mismatched} total={counts.mismatched} />}
    </Problem>}
    {counts.unreadable > 0 && <Problem title={uiT("タグを読めないもの {{count}} 件", { count: counts.unreadable })} />}
    {duplicateTotal > 0 && <Problem title={uiT("同じ ID のタグが複数あり、どれが元か決められないもの {{count}} 組（どれも書き換えません）", { count: duplicateTotal })}>
      {duplicates.length > 0 && <ProblemList total={duplicateTotal} items={duplicates.map(item => ({ key: item.id, text: item.paths.join(uiT("、")) }))} />}
    </Problem>}
    {brokenTotal > 0 && <Problem title={uiT("指す先が見つからない参照 {{count}} 件", { count: brokenTotal })}>
      {broken.length > 0 && <ProblemList total={brokenTotal} items={broken.map(item => ({ key: `${item.path}:${item.field}`,
        text: uiT("{{path}} の{{field}}", { path: item.path, field: linkFieldText(item.field) }) }))} />}
    </Problem>}
  </>
}

/**
 * 1 行の描き方。整備では直らない物（problems、Issue #94・#115）と押す前の案内（plan）を、数えた件数と選んだ件数
 * （limit）から対象ごとに決める。未整備の件数そのものは出さない（結果は直近の一括整備の記録で示す、#235）。
 * 対象ごとの「整備する」と案内は #236 で外すまで残す。
 * tagging は LLM でタグを補う段があるか（あるときだけ件数を選べる、#3433）。attention は整備では直らない物が
 * あるか（行は出すが「整備する」は出さない、Issue #94）。
 */
type RowView = {
  needsWork: boolean
  attention: boolean
  tagging: boolean
  /** MAINTENANCE.md を使えない旨の通知（`rejectionOf`）。あれば押せない（viewOf が付ける）。 */
  rejected: ReactNode
  problems: ReactNode
  plan: ReactNode
}

/** 対象ごとの件数だけから決まる部分（拒否と attention は viewOf が付ける）。 */
type CountsView = Omit<RowView, "rejected" | "attention">

type SniffCounts = NonNullable<DobermanMinutesStatus["sniff"]>

/** 整理ルール（MAINTENANCE.md）の無い対象（#9）。数えられて、対象フォルダがあり、maintenance の欄が無いもの。 */
function rowsWithoutMaintenance(counts: SniffCounts) {
  return TARGET_ROWS.filter(({ target }) => {
    const value = counts[target]
    if (!value || "error" in value) return false
    if (!isCounted(value)) return false
    return value.maintenance === undefined
  })
}

/**
 * しまう予定。sorting は MAINTENANCE.md のフォルダへの振り分けか（CLI の bury.layout が maintenance、#3393）で、
 * そのときだけ振り分け先をまだ判断していない件数（waiting）を数える。一覧の無い organize: month は日付の整理のまま。
 */
function burial(counts: { movable?: number; bury?: DobermanSniffBuryPlan }) {
  const sorting = counts.bury?.layout === "maintenance"
  return { sorting, movable: counts.movable ?? 0, waiting: sorting ? counts.bury?.judge?.remaining ?? 0 : 0 }
}

function minutesView(counts: DobermanMinutesSniffCounts, limit: DobermanPatrolLimit): CountsView {
  const { sorting, movable, waiting } = burial(counts)
  return {
    needsWork: counts.incomplete > 0 || counts.index === "stale" || movable > 0 || waiting > 0,
    tagging: counts.incomplete > 0,
    problems: <TagProblems counts={counts} retag={uiT("議事録の先頭のタグ（--- で囲んだ部分）を直すか消すと、次の整備で付け直します。")} />,
    plan: <Plan llm={counts.incomplete > 0 || waiting > 0}>
      {movable > 0 && <li>{sorting
        ? uiT("議事録 {{count}} 件を MAINTENANCE.md のフォルダへ移します。", { count: movable })
        : uiT("先月までの議事録 {{count}} 件を月別フォルダへ移します。", { count: movable })}</li>}
      {waiting > 0 && <li>{uiT("「整備する」を押すと、ドーベルマンが整理ルールに沿って、AI で最大 {{limit}} 件の議事録の保存先を選びます。合うフォルダがない議事録は、今の場所に残します。", { limit: DOBERMAN_JUDGE_LIMIT })}</li>}
      {counts.incomplete > 0 && <li>{uiT("LLM で古い順に最大 {{limit}} 件、タグ（参加者・話題など）を補完します。残りはもう一度押すと続きから進みます。", { limit })}</li>}
    </Plan>,
  }
}

// 人が書いた目次（unmarked）は patrol が上書きしないので、行を出す理由にしない（議事録と同じ）。
// 移せる作業・振り分けを待つ作業があるだけでも押せる（#3308・#3393。月が替わっても目次は古くならないので、
// 目次の状態では分からない）。
function workView(counts: DobermanWorkSniffCounts, limit: DobermanPatrolLimit): CountsView {
  const { sorting, movable, waiting } = burial(counts)
  return {
    needsWork: counts.incomplete > 0 || counts.index === "stale" || movable > 0 || waiting > 0,
    tagging: counts.incomplete > 0,
    problems: <TagProblems counts={counts} retag={uiT("作業フォルダの TAG.md を直すか消すと、次の整備で付け直します。")} />,
    plan: <Plan llm={counts.incomplete > 0 || waiting > 0}>
      {movable > 0 && <li>{sorting
        ? uiT("作業 {{count}} 件を MAINTENANCE.md のフォルダへ移します（名前は変えません）。", { count: movable })
        : uiT("先月までの作業 {{count}} 件を月・年のフォルダへ移します（名前は変えません）。", { count: movable })}</li>}
      {waiting > 0 && <li>{uiT("「整備する」を押すと、ドーベルマンが整理ルールに沿って、AI で最大 {{limit}} 件の作業の保存先を選びます。合うフォルダがない作業は、今の場所に残します。", { limit: DOBERMAN_JUDGE_LIMIT })}</li>}
      {counts.incomplete > 0 && <li>{uiT("LLM で新しい順に最大 {{limit}} 件、タグの空の項目を補います。値のある項目は書き換えません。残りはもう一度押すと続きから進みます。", { limit })}</li>}
    </Plan>,
  }
}

// 移す件数は MAINTENANCE.md のフォルダへの振り分け（#3393）のときだけ数える。1 件ずつのフォルダへの移動は
// 今までどおり、調べる件数だけで出す。
function dataView(counts: DobermanDataSniffCounts, limit: DobermanPatrolLimit): CountsView {
  const llm = counts.incomplete > 0
  const { sorting, waiting } = burial(counts)
  const movable = sorting ? counts.movable ?? 0 : 0
  return {
    needsWork: llm || counts.index === "stale" || movable > 0 || waiting > 0,
    tagging: llm,
    problems: <TagProblems counts={counts} retag={uiT("データのフォルダの TAG.md を直すか消すと、次の整備で付け直します。")} />,
    plan: <Plan llm={llm || waiting > 0}>
      {movable > 0 && <li>{uiT("データ {{count}} 件を、MAINTENANCE.md の一覧のフォルダか、1 件ずつ日付と短い名前のフォルダへ移します。", { count: movable })}</li>}
      {waiting > 0 && <li>{uiT("「整備する」を押すと、ドーベルマンが整理ルールに沿って、AI で最大 {{limit}} 件のデータの保存先を選びます。合うフォルダがないデータは、中身を調べたあと、日付と短い名前を付けたフォルダに 1 件ずつ移します。月ごとに整理する設定なら、年月のフォルダの下に作ります。", { limit: DOBERMAN_JUDGE_LIMIT })}</li>}
      {llm && <li>{uiT("1 回で最大 {{limit}} 件を LLM で調べます。調べるときはファイルの中身を読みます（同期フォルダでは、そのときにダウンロードされます）。", { limit })}</li>}
    </Plan>,
  }
}

/**
 * 数えられた対象の描き方。数えていない・数えられなかったら undefined。MAINTENANCE.md が拒否されて
 * いれば、patrol はその対象で何もしないので押せるようにしない（#3255・#3393）。
 */
function viewOf(target: DobermanSniffTarget, counts: SniffCounts, limit: DobermanPatrolLimit): RowView | undefined {
  const value = counts[target]
  if (!value || "error" in value) return undefined
  const view = target === "minutes" ? minutesView(value as DobermanMinutesSniffCounts, limit)
    : target === "work" ? workView(value as DobermanWorkSniffCounts, limit)
    : dataView(value as DobermanDataSniffCounts, limit)
  const rejected = rejectionOf(value)
  return { ...view, rejected, attention: hasTagProblems(value), needsWork: !rejected && view.needsWork }
}

/** 1 回に LLM で補う件数を選ぶ（#3433）。既定は 20 件で、まとまった滞留には 50 件を選べる。 */
function LimitChoice({ value, disabled, onChange }: { value: DobermanPatrolLimit; disabled: boolean; onChange: (limit: DobermanPatrolLimit) => void }) {
  return (
    <div role="group" aria-label={uiT("1 回の件数")} className="flex shrink-0 gap-0.5 rounded-lg bg-muted p-0.5">
      {DOBERMAN_PATROL_LIMITS.map(limit => (
        <Button key={limit} variant="ghost" size="sm" disabled={disabled} aria-pressed={value === limit} onClick={() => onChange(limit)}
          className={value === limit ? "h-7 rounded-md bg-background px-2.5 text-xs shadow-sm" : "h-7 rounded-md px-2.5 text-xs text-muted-foreground"}>
          {uiT("{{count}} 件", { count: limit })}
        </Button>
      ))}
    </div>
  )
}

function SniffResult({ result }: { result: NonNullable<DobermanPatrolJob["result"]> }) {
  return (
    <div className="space-y-1 text-xs" role="status">
      {result.target === "minutes" && <MinutesResult result={result} />}
      {result.target === "work" && <WorkResult result={result} />}
      {result.target === "data" && <DataResult result={result} />}
    </div>
  )
}

const isRunning = (job: DobermanPatrolJob | undefined) => job?.status === "running" || job?.status === "stopping"

/** `HH:MM`（その日のうちに見返す前提なので日付は出さない）。 */
const clockText = (at: number) => {
  const d = new Date(at)
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`
}

/**
 * 終わった実行の結果の枠（#3258）。終わった後で件数が取り直されたら（previous）、今の件数と並べて読み違えないよう、
 * 区切り線と「前回の結果（HH:MM）」の見出しを付けて薄く出す。結果は消さない（失敗した対象などを後から見返せる）。
 */
function PreviousFrame({ job, children }: { job: DobermanPatrolJob; children: ReactNode }) {
  if (!job.previous) return <>{children}</>
  return (
    <div role="group" aria-label={uiT("前回の結果")} className="space-y-1 border-t pt-2 opacity-70">
      <p className="text-xs text-muted-foreground">{uiT("前回の結果（{{time}}）", { time: clockText(job.finishedAt ?? job.startedAt) })}</p>
      {children}
    </div>
  )
}

function SniffRow({ projectDir, label, stopped, view, pages, job, otherRunning, limit, onLimit, onStart, onStop }: {
  projectDir: string
  label: string
  stopped: string
  view: RowView | undefined
  /** 目次の実在する全ページ（#3608）。整備の結果の有無に依らず、あれば「目次を開く」を出す。 */
  pages: string[]
  job: DobermanPatrolJob | undefined
  /** 同じプロジェクトでほかの対象の整備が走っている（終わるまで押せない）。 */
  otherRunning: boolean
  limit: DobermanPatrolLimit
  onLimit: (limit: DobermanPatrolLimit) => void
  onStart: () => void
  onStop: () => void
}) {
  const running = isRunning(job)
  const waitNote = uiT("ほかの整備が終わると押せます")
  return (
    <li className="space-y-2 rounded-xl border px-3 py-2.5" aria-label={label}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 text-xs text-muted-foreground">
          <p className="text-sm font-medium text-foreground">{label}</p>
          {view?.problems}
          <IndexPages projectDir={projectDir} label={uiT("目次を開く")} pages={pages} />
        </div>
        {running
          ? <Button variant="outline" size="sm" disabled={job?.status === "stopping"} onClick={onStop}>{job?.status === "stopping" ? uiT("停止中…") : uiT("停止")}</Button>
          : view?.needsWork && <div className="flex items-center gap-2">
            {view.tagging && <LimitChoice value={limit} disabled={otherRunning} onChange={onLimit} />}
            <Button size="sm" disabled={otherRunning} title={otherRunning ? waitNote : undefined} onClick={onStart}>{uiT("整備する")}</Button>
          </div>}
      </div>
      {!running && view?.needsWork && otherRunning && <p className="text-xs text-muted-foreground">{waitNote}</p>}
      {!running && view?.rejected}
      {!running && view?.needsWork && view.plan}
      {/* patrol は途中経過を出さないので、進み具合は経過時間で示す。 */}
      {running && <div className="flex items-baseline gap-1">
        <p role="status" className="text-xs">{job?.status === "stopping" ? uiT("停止中…") : uiT("整備中…")}</p>
        <ThinkingIndicator startedAt={job?.startedAt} />
      </div>}
      {job && !running && <PreviousFrame job={job}>
        {job.status === "completed" && job.result && <SniffResult result={job.result} />}
        {job.status === "stopped" && <StatusNote tone="muted" role="status">{stopped}</StatusNote>}
        {job.status === "failed" && <StatusNote tone="error" role="alert">{uiT("整備が完了しませんでした: {{value0}}", { value0: job.error ?? "" })}</StatusNote>}
      </PreviousFrame>}
    </li>
  )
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

/** 記録上の失敗があるか（呼び出しの失敗の集計で、ファイル数ではない）。 */
const hasFailures = (entry: DobermanPatrolTargetRun) => (entry.failed ?? 0) > 0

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

/** 対象が整備しきれたとは言えないか（done でも記録上の失敗があれば問題とする）。 */
const targetProblem = (entry: DobermanPatrolTargetRun) => entry.state !== "done" || hasFailures(entry)

/**
 * 問題のあった対象の詳細（#235）。記録された理由・失敗件数・残り件数と、次にできること。失敗件数は呼び出しの集計で
 * ファイル数や今の未整備の件数ではない。残りの null（数えていない）は 0 と別に「記録されていません」とする。
 */
function TargetDetail({ entry }: { entry: DobermanPatrolTargetRun }) {
  const next = entry.state === "rejected" ? uiT("整理ルール（MAINTENANCE.md）を直してから、「今すぐ整備する」を押してください。")
    : uiT("「今すぐ整備する」を押すと、続きから整備します。")
  return (
    <details className="pl-2">
      <summary className="cursor-pointer">{uiT("詳細を見る")}</summary>
      <p>{entry.reason ? uiT("理由: {{reason}}", { reason: targetReasonText(entry.reason) }) : uiT("理由は記録されていません")}</p>
      {hasFailures(entry) && <p>{uiT("記録上の失敗: {{count}} 件（処理の回数で、ファイルの数とは限りません）", { count: entry.failed })}</p>}
      {typeof entry.remaining === "number" && entry.remaining > 0 && <p>{uiT("記録上の残り: {{count}} 件", { count: entry.remaining })}</p>}
      {entry.remaining === null && entry.state !== "done" && <p>{uiT("残りの件数は記録されていません")}</p>}
      <p>{next}</p>
    </details>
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

/**
 * 直近の一括整備 1 回の記録（#235）。開始日時（端末のローカル時刻）と自動・手動、対象ごとの結果を出す。記録に無い対象は
 * 「対象外」とし、別の回の結果で埋めない。結果は実行時点の記録で、今もすべて整備済みとは言わない。
 */
function LastPatrolRun({ run }: { run: DobermanPatrolRun }) {
  const at = run.started_at ? checkedDate(run.started_at) : uiT("日時不明")
  const trigger = run.trigger === "auto" ? uiT("自動") : run.trigger === "manual" ? uiT("手動") : null
  const outcome = runOutcomeNote(run)
  return (
    <div className="space-y-1 text-xs" role="group" aria-label={uiT("直近の一括整備")}>
      <p className="text-muted-foreground">{trigger ? uiT("最終実行: {{at}}（{{trigger}}）", { at, trigger }) : uiT("最終実行: {{at}}", { at })}</p>
      {outcome && <StatusNote tone={outcome.tone} role={outcome.tone === "error" ? "alert" : "status"}>{outcome.text}</StatusNote>}
      <ul className="space-y-0.5">
        {TARGET_ROWS.map(({ target, label }) => {
          const entry = run.targets[target]
          const problem = entry !== undefined && targetProblem(entry)
          return <li key={target} aria-label={label()}>
            <span className="inline-block w-16 text-muted-foreground">{label()}</span>
            {entry ? <span className={problem ? "text-destructive" : undefined}>{targetStateText(entry)}</span>
              : <span className="text-muted-foreground">{uiT("この回は対象外")}</span>}
            {entry && problem && <TargetDetail entry={entry} />}
          </li>
        })}
      </ul>
    </div>
  )
}

/**
 * 直近の一括整備の欄の中身（#235）。終わりの記録なしで終わった今回の実行（停止・失敗）は、前回の記録を今回の結果として
 * 見せずに、その旨だけを出す。記録が空（null）は未実行とも完了とも言わず、問い合わせの失敗とは分けて出す。
 */
function LastPatrolNotes({ last }: { last: DobermanLastPatrol }) {
  const { run, failed, ended } = last
  return <>
    {failed && <StatusNote tone="error" role="alert">{uiT("整備結果の取得に失敗しました（{{reason}}）。", { reason: failed })}</StatusNote>}
    {ended?.status === "stopped" && <StatusNote tone={ended.recorded === true ? "muted" : "error"} role={ended.recorded === true ? "status" : "alert"}>
      {ended.recorded === true ? uiT("停止しました。整備済みの分は残ります。対象ごとの結果は、次に案件を開いたときに表示します。")
        : ended.recorded === false ? uiT("停止の記録を確認できません。")
        : uiT("停止の記録に失敗しました。")}</StatusNote>}
    {ended?.status === "failed" && <StatusNote tone="error" role="alert">{uiT("整備が完了しませんでした（{{reason}}）。", { reason: ended.error })}</StatusNote>}
    {run === null && <p role="status" className="text-xs text-muted-foreground">{uiT("整備記録を確認できません")}</p>}
    {run && <LastPatrolRun run={run} />}
  </>
}

/**
 * 「今すぐ整備する」（#226）と、直近の一括整備の結果（#235）。押すと確認なしで全対象を整備する。何をするかは
 * 押す前から常に書いておく。ほかの整備が動いている間は押せない。整備中は結果を出さず、終わったら新しい結果に替える。
 * 手動の終わり方の知らせは、結果に出ない「始めなかった」（busy）だけ出す（自動と手動で結果を二重に出さない）。
 */
function ManualPatrolRow({ manual, last, running, disabled, onStart }: { manual?: DobermanManualPatrol; last?: DobermanLastPatrol; running: boolean; disabled: boolean; onStart: () => void }) {
  return <li className="space-y-2 rounded-xl border px-3 py-2.5" aria-label={uiT("まとめて整備")}>
    <div className="flex items-center justify-between gap-2">
      <div>
        <p className="text-sm font-medium">{uiT("まとめて整備")}</p>
        <p className="text-xs text-muted-foreground">{uiT("議事録・作業・データをまとめて整備します。AI を使い、整理ルールに従ってファイルを移動することがあります。")}</p>
      </div>
      <Button size="sm" variant="outline" className="shrink-0" disabled={disabled} onClick={onStart}>{uiT("今すぐ整備する")}</Button>
    </div>
    {!running && manual?.status === "busy" && <StatusNote tone="muted" role="status">{uiT("ほかの整備が実行中のため、始めませんでした。")}</StatusNote>}
    {!running && last && <LastPatrolNotes last={last} />}
  </li>
}

/**
 * 整備では直らない物（Issue #94）も MAINTENANCE.md の問題も実行も結果も目次も無い対象の行は出さない。
 * 目次がある対象の行には、整備の結果の有無に依らず「目次を開く」を出す。ルーチンの目次（Issue #94。整備の対象では
 * ない）はルーチンの行にまとめる（#3608）。対象の行が 1 つも無くても、「今すぐ整備する」と直近の一括整備の結果（#226・
 * #235）があるので欄は出す。未整備の件数・数えている途中・数えられなかったことは出さない（#235）。
 */
export function DobermanSniffSection({ projectDir }: { projectDir: string }) {
  useUiTranslation()
  const { minutes, patrols, startPatrol, stopPatrol, autoPatrols = {}, stopAutoPatrol, startManualPatrol, manualPatrols, patrolChecks = {}, lastPatrols = {}, select, proposalStatus, refreshMinutes, dismissProposal, tidyStatus = {} } = useDobermanChat()
  // 「提案を見送る」（Issue #120）の実行中と、見送れなかったときの知らせ。
  const [dismissing, setDismissing] = useState(false)
  const [dismissFailure, setDismissFailure] = useState<{ tone: 'muted' | 'error'; text: string } | null>(null)
  const onDismiss = () => {
    setDismissing(true)
    setDismissFailure(null)
    dismissProposal(projectDir).then(result => {
      if (result.outcome !== 'dismissed') setDismissFailure({ tone: 'muted', text: dismissNote(result.outcome) })
    }).catch((error: unknown) => {
      setDismissFailure({ tone: 'error', text: uiT("提案を見送れませんでした: {{reason}}", { reason: error instanceof Error ? error.message : String(error) }) })
    }).finally(() => setDismissing(false))
  }
  // 「標準のルールを置く」を押したときの行の対象。開いている間は、件数が数え直されても入れ替えない。
  const [maintenanceTargets, setMaintenanceTargets] = useState<DobermanSniffTarget[] | null>(null)
  // 自動整備（#3489）の間は手動の整備を押せない。止めるのは「作業」の一覧の行から来るこの欄で。
  const autoPatrol = autoPatrols[projectDir]
  // 選んだ件数は欄を開いている間だけ覚える。開き直すと既定の 20 件に戻る（#3433）。
  const [limits, setLimits] = useState<Partial<Record<DobermanSniffTarget, DobermanPatrolLimit>>>({})
  const status = minutes[projectDir]
  const proposal = proposalStatus[projectDir]
  const tidy = tidyStatus[projectDir]
  const requests = pendingRequests(proposal, tidy)
  const pendingProposal = requests.find(({ kind }) => kind === 'proposal')
  const pendingTidy = requests.find(({ kind }) => kind === 'tidy')
  const proposalMessage = pendingProposal ? uiT("返事待ち")
    : proposal?.status === 'checking' ? uiT("議事録を確認中…")
    : proposal?.status === 'baseline' ? uiT("次回から、追加・変更された議事録を確認します")
    : proposal?.status === 'failed' ? uiT("議事録を確認できませんでした")
    : uiT("更新提案はありません")
  // 文字数上限を超えた版の整理の提案（#3735）。あるときは「更新提案はありません」を出さない（警告と食い違って見えるため）
  const quiet = !proposal || proposal.status === 'no_proposal'
  const counts = status?.sniff ?? {}
  // 数え終えていない間は、整理ルールの有無が確定していない（#9）。件数や数えている途中であることは出さない（#235）。
  const counting = (status?.pending ?? []).length > 0 && !status?.failed
  const jobs = patrols[projectDir] ?? {}
  const runningTarget = TARGET_ROWS.find(({ target }) => isRunning(jobs[target]))?.target
  const indexes = status?.indexes ?? []
  const rows = TARGET_ROWS.map(row => {
    const limit = limits[row.target] ?? DOBERMAN_PATROL_LIMIT
    const pages = indexes.find(index => "target" in index && index.target === row.target)?.pages ?? []
    return { ...row, limit, view: viewOf(row.target, counts, limit), pages, job: jobs[row.target] }
  }).filter(row => row.view?.needsWork || row.view?.attention || row.view?.rejected || row.job || row.pages.length > 0)
  const routinePages = indexes.find(index => "target" in index && index.target === "routine")?.pages ?? []
  // 整理ルールの無い対象（#9）。数えている途中は確定していないので出さない。
  const withoutMaintenance = counting ? [] : rowsWithoutMaintenance(counts)
  const check = patrolChecks[projectDir]
  return (
    <section aria-label={uiT("整備")}>
      <h3 className="px-2 pb-2 text-sm font-medium">{uiT("整備")}</h3>
      {check && <PatrolCheckNote check={check} />}
      {autoPatrol && <div className="mb-2 flex items-center justify-between gap-2 px-2">
        <div className="flex items-baseline gap-1">
          <p role="status" className="text-xs">{autoPatrol.status === "stopping" ? uiT("停止中…")
            : autoPatrol.manual ? uiT("まとめて整備しています") : uiT("自動で整備しています")}</p>
          <ThinkingIndicator startedAt={autoPatrol.startedAt} />
        </div>
        <Button variant="outline" size="sm" disabled={autoPatrol.status === "stopping"} onClick={() => stopAutoPatrol(projectDir)}>
          {autoPatrol.status === "stopping" ? uiT("停止中…") : uiT("停止")}</Button>
      </div>}
      <ul className="space-y-2">
        <ManualPatrolRow manual={manualPatrols[projectDir]} last={lastPatrols[projectDir]} running={autoPatrol !== undefined}
          disabled={autoPatrol !== undefined || runningTarget !== undefined}
          onStart={() => startManualPatrol(projectDir)} />
        {(proposal || tidy) && <li className="flex items-center justify-between gap-2 rounded-xl border px-3 py-2.5">
          <div>
            <p className="text-sm font-medium">{uiT("キーコンテクスト")}</p>
            {!(tidy && quiet) && <p role="status" className="text-xs text-muted-foreground">{proposalMessage}</p>}
            {pendingProposal && <ConsentNote consent={pendingProposal.consent} />}
            {tidy && <p role="status" className="text-xs text-muted-foreground">
              {tidy.status === 'checking' ? uiT("整理の案を作成中…") : uiT("整理の提案があります")}</p>}
            {pendingTidy && <ConsentNote consent={pendingTidy.consent} />}
            {dismissFailure && <StatusNote tone={dismissFailure.tone} role={dismissFailure.tone === 'error' ? 'alert' : 'status'}>{dismissFailure.text}</StatusNote>}
          </div>
          <div className="flex shrink-0 flex-col items-end gap-1">
            {requests.map(({ kind, chatKey }) => {
              const open = <Button key={kind} size="sm" onClick={() => select(projectDir, chatKey)}>
                {kind === 'proposal' ? uiT("提案を見る") : uiT("整理の提案を見る")}
              </Button>
              // 見送れるのは更新案だけ（Issue #120）。
              return kind === 'proposal' ? <div key={kind} className="flex gap-1">
                <Button size="sm" variant="outline" disabled={dismissing} onClick={onDismiss}>{dismissing ? uiT("見送り中…") : uiT("提案を見送る")}</Button>
                {open}
              </div> : open
            })}
          </div>
        </li>}
        {withoutMaintenance.length > 0 && <li className="flex items-center justify-between gap-2 rounded-xl border px-3 py-2.5" aria-label={uiT("整理ルール")}>
          <div>
            <p className="text-sm font-medium">{uiT("整理ルール")}</p>
            <p role="status" className="text-xs text-muted-foreground">{uiT("整理ルールがありません: {{targets}}", {
              targets: withoutMaintenance.map(row => row.label()).join(" / "),
            })}</p>
          </div>
          <Button size="sm" variant="outline" onClick={() => setMaintenanceTargets(withoutMaintenance.map(row => row.target))}>{uiT("標準のルールを置く")}</Button>
        </li>}
        {rows.map(({ target, label, stopped, limit, view, pages, job }) => <SniffRow key={target} projectDir={projectDir} label={label()} stopped={stopped()}
          view={view} pages={pages} job={job} otherRunning={autoPatrol !== undefined || (runningTarget !== undefined && runningTarget !== target)}
          limit={limit} onLimit={next => setLimits(prev => ({ ...prev, [target]: next }))}
          onStart={() => startPatrol(projectDir, target, limit)} onStop={() => stopPatrol(projectDir, target)} />)}
        {routinePages.length > 0 && <li className="space-y-1 rounded-xl border px-3 py-2.5" aria-label={uiT("ルーチン")}>
          <p className="text-sm font-medium">{uiT("ルーチン")}</p>
          <IndexPages projectDir={projectDir} label={uiT("目次を開く")} pages={routinePages} />
        </li>}
      </ul>
      {maintenanceTargets && <DobermanMaintenanceInitDialog projectDir={projectDir} targets={maintenanceTargets} onClose={() => setMaintenanceTargets(null)}
        onApplied={() => refreshMinutes(projectDir)} />}
    </section>
  )
}
