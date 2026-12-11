// OS ネイティブダイアログの薄いラッパー。`@tauri-apps/*` の import を lib に閉じる
// 層責務（CLAUDE.md「desktop（Tauri アプリ）」）のための境界で、hooks/pages からは
// この関数を呼ぶ（#1015）。

import { renderUiMessage } from "@/lib/i18n"
import type { UiText } from "@/lib/ui-message"

import { open, save } from '@tauri-apps/plugin-dialog'

/** ネイティブのフォルダ選択（Open）ダイアログを開く。既存フォルダのインポートと、新規
 * プロジェクトの**作成先の親フォルダ**選択の両方で使う。キャンセル時は null を返す。
 *
 * 経緯: #1215 は「Open で親を選び、アプリ内で子フォルダ名を入力する」2 段だったが、#1264 で
 * 「Open ＝ 既存を選ぶ＝インポートの意味論」との混同を嫌って保存（Save）ダイアログ 1 本へ
 * 寄せた。この判断は macOS の NSSavePanel（名前＋場所のシート）の見え方を前提にしており、
 * Windows の `IFileSaveDialog` が `ファイル名` / `ファイルの種類` / `保存` のファイル保存 UI
 * 固定である点を織り込んでいなかった（#1863）。そこで両 OS 共通で Open + アプリ内の
 * 「新規フォルダ名」入力欄へ戻した。インポートとの区別は名前欄の有無とラベルが担う。 */
export async function chooseDirectory(): Promise<string | null> {
  const selected = await open({ directory: true, multiple: false })
  return typeof selected === 'string' ? selected : null
}

/** ネイティブのファイル選択（Open）ダイアログで、既存のファイル 1 つを選ばせる。キャンセル時は null。 */
export async function chooseFile(filter: { name: string; extensions: string[] }): Promise<string | null> {
  const selected = await open({ directory: false, multiple: false, filters: [filter] })
  return typeof selected === 'string' ? selected : null
}

/** ネイティブのファイル保存（Save）ダイアログで、書き出し先の絶対パスを選ばせる。
 * SBOM（#2094）と第三者ライセンス告知（#2096）の書き出し用。`<a download>` は Tauri webview で
 * 効かないので、保存先の決定は OS のダイアログに委ね、実際の書き込みは Rust 側の command が行う。
 * キャンセル時は null。
 *
 * title / filter に既定値を置かないのは、**何を保存しようとしているかを呼び出し側が必ず言う**
 * ようにするため（既定のまま別のものを保存すると、ダイアログが嘘をつく）。 */
export async function chooseSavePath(
  defaultName: string,
  dialog: { title: UiText; filter: { name: string; extensions: string[] } },
): Promise<string | null> {
  const selected = await save({
    title: renderUiMessage(dialog.title),
    defaultPath: defaultName,
    filters: [dialog.filter],
  })
  return typeof selected === 'string' ? selected : null
}
