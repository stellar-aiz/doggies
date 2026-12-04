import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { translate as uiT } from './i18n'
import { appendAppLog } from './app-log'
import { fileFailure, openProjectFile } from './project-files'
import { REPO_ROOT } from './repoRoot'

// ファイルをクリックしたときの共通の画面（#3140）の、画面に依存しない部品。

/** 共通の画面の大きさ（#1410・#2962 の .md・画像の画面と同じ）。 */
export const FILE_PREVIEW_SIZE = "max-w-[min(92vw,72rem)] sm:max-w-[min(92vw,72rem)]"

/**
 * 開いた直後のフォーカスを、ボタンではなく画面（ダイアログのウィンドウ）に当てる（#3140）。
 * 既定では最初のボタン（「既定のアプリで開く」）に当たり、そのまま Enter でアプリが開いてしまうため。
 * 中身がすでにフォーカスを持つとき（編集モードで開く .md など）は Radix がこの処理を呼ばない。
 */
export function focusDialogWindow(event: Event): void {
  event.preventDefault()
  if (event.currentTarget instanceof HTMLElement) event.currentTarget.focus()
}

/** 既定のアプリで開く・フォルダを開くの記録。診断のための配管なので、書き込み失敗で画面を落とさない。 */
export function recordFileAction(message: string): void {
  try {
    void appendAppLog(message).catch((logError) => {
      console.error("[file-open] failed to append app log", logError)
    })
  } catch (logError) {
    console.error("[file-open] failed to append app log", logError)
  }
}

/** 開けなかった理由（Rust 側 `FileFailure` の kind）を、利用者に見せる文にする。 */
export function fileFailureMessage(kind: string): string {
  switch (kind) {
    case "missing": return uiT("ファイルが見つかりません。")
    case "too_large": return uiT("ファイルが大きすぎるため、中身を表示しません。")
    case "path": return uiT("プロジェクトの外のファイルは開けません。")
    // フォルダをたどれない（途中のフォルダが無い・プロジェクトの外を指すジャンクションやリンクを通る）。
    case "parent": return uiT("途中のフォルダをたどれないため開けません（フォルダが無いか、プロジェクトの外を指すリンクを通っています）。")
    case "extension":
    case "name": return uiT("この種類のファイルは開けません。")
    case "unsafe_entry": return uiT("リンク・ハードリンクなど、普通のファイルではないため開けません。")
    case "locked": return uiT("ほかのアプリが使用中のため読めません。")
    case "open": return uiT("このファイルを開けるアプリが見つからないか、開けませんでした。")
    default: return uiT("ファイルを読み込めませんでした。")
  }
}

/**
 * 画面を出さずに既定のアプリで開く（表の onClick が open の種類と、画面の「既定のアプリで開く」ボタン）。
 * 断った・開けなかったときは理由を返す（呼び出し側が画面に出す）。
 */
export async function openWithDefaultApp(projectDir: string, relPath: string, from: string): Promise<string | null> {
  try {
    await openProjectFile(projectDir, relPath)
    recordFileAction(`[file-open] opened: ${relPath} (from: ${from})`)
    return null
  } catch (error) {
    const failure = fileFailure(error)
    const outcome = failure.kind === "open" ? "failed" : "rejected"
    recordFileAction(`[file-open] ${outcome}: ${relPath} (from: ${from}) kind=${failure.kind}`)
    return fileFailureMessage(failure.kind)
  }
}

/** 選べる文字コード。既定は UTF-8 で、UTF-8 として読めなければ Shift_JIS（CP932）で表示し直す。 */
export const ENCODINGS = [
  { value: "utf-8", label: "UTF-8" },
  { value: "shift_jis", label: "Shift_JIS" },
] as const
export type Encoding = (typeof ENCODINGS)[number]["value"]

/** バイト列を文字列にする。UTF-8 の先頭の BOM は TextDecoder が取り除く。 */
export function decodeText(bytes: ArrayBuffer, encoding: Encoding): string | null {
  try {
    return new TextDecoder(encoding, { fatal: encoding === "utf-8" }).decode(bytes)
  } catch {
    return null
  }
}

/**
 * doggies のウィンドウが外部のページへ移ろうとして止めたとき（Rust 側 `navigation_guard`。PDF の中のリンクなど）に
 * 呼ばれる。戻り値の関数で購読をやめる。イベント名は Rust 側 `BLOCKED_EVENT` と揃える。
 */
export function onNavigationBlocked(handler: () => void): Promise<() => void> {
  return listen('navigation-blocked', () => handler())
}

/**
 * PDF の無害化のレイヤー（native の `pdf_guard.rs`）が決めた見せ方（#3337）。
 * - not_pdf: PDF として読めない。理由だけが来るので、doggies の案内を出す
 * - as_is: 「動くもの」の印が無かった。元のまま
 * - sanitized: 印があったので、同梱の doggies で作り直した。`found` は元にあった印
 * - needs_consent: 作り直せなかった・確かめきれなかった。利用者が選んだときだけ元のまま見せる
 */
export type PdfView =
  | { view: 'not_pdf'; reason: string }
  | { view: 'as_is' }
  | { view: 'sanitized'; found: Record<string, number> }
  | { view: 'needs_consent'; reason: string; found: Record<string, number> }

/**
 * 共通の画面に出す PDF を読む。PDF はこの入口からしか読めない（native の `read_project_preview` は PDF を扱わない）ので、
 * どの PDF も無害化のレイヤーを通る。native は 1 行の JSON（見せ方）と改行に続く PDF のバイト列を返す。
 */
export async function readProjectPdf(projectDir: string, relPath: string): Promise<{ pdf: PdfView; bytes: ArrayBuffer }> {
  const raw: ArrayBuffer = await invoke('read_project_pdf', { projectDir, relPath, repoRoot: REPO_ROOT })
  return splitPdfResponse(raw)
}

/** native の返り値を、見せ方と PDF のバイト列に分ける。形が違えば例外にする（黙って元の PDF を見せない）。 */
export function splitPdfResponse(raw: ArrayBuffer): { pdf: PdfView; bytes: ArrayBuffer } {
  const all = new Uint8Array(raw)
  const newline = all.indexOf(0x0a)
  if (newline < 0) throw { kind: 'pdf_response', message: 'missing header' }
  const pdf = JSON.parse(new TextDecoder().decode(all.subarray(0, newline))) as PdfView
  if (pdf.view !== 'not_pdf' && pdf.view !== 'as_is' && pdf.view !== 'sanitized' && pdf.view !== 'needs_consent') {
    throw { kind: 'pdf_response', message: `unknown view ${String((pdf as { view?: unknown }).view)}` }
  }
  return { pdf, bytes: raw.slice(newline + 1) }
}

/**
 * 無害化で取り除いた「動くもの」を、利用者に伝わる名前にする（重複はまとめ、並びは固定）。
 * 名前は native の `pdf_guard.rs` の `ACTIVE_NAMES`。知らない名前は「そのほかの動くもの」にまとめる。
 */
const REMOVED_LABELS: ReadonlyArray<[string, readonly string[]]> = [
  ['スクリプト', ['JavaScript', 'JS']],
  ['開いたときや操作したときに自動で動く処理', ['AA']],
  ['ほかのプログラムの起動', ['Launch']],
  ['フォームの送信・読み込み', ['SubmitForm', 'ImportData']],
  ['ほかのファイルへのリンク', ['GoToR', 'GoToE']],
  ['添付ファイル', ['EmbeddedFile']],
  ['動画などの埋め込み・動的なフォーム', ['RichMedia', 'XFA']],
]

export function removedLabels(found: Record<string, number>): string[] {
  const names = Object.keys(found).filter((name) => found[name] > 0)
  const known = new Set(REMOVED_LABELS.flatMap(([, keys]) => keys))
  const labels = REMOVED_LABELS.filter(([, keys]) => keys.some((key) => names.includes(key))).map(([label]) => uiT(label))
  if (names.some((name) => !known.has(name))) labels.push(uiT('そのほかの動くもの'))
  // 暗号化などで印が見つからないまま作り直したときも、何かを取り除いた可能性があることは伝える。
  return labels.length ? labels : [uiT('確かめきれなかった動くもの')]
}
