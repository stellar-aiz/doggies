import { uiMessage } from "@/lib/ui-message"
// 同梱 SBOM（CycloneDX 1.6）の取得と、画面に出すための導出（#2094・表示専用）。
//
// 取得は models.ts と同じ「1 イベントで resolve する Promise アダプタ」で
// `doggies deps sbom --json` を叩く。SBOM は 1 セッション中変わらない（配布物に同梱された
// 静的ファイル）ので getCoreVersion / getModels と同様にメモ化し、タブを開き直すたびに
// サブプロセスを再起動しない。
//
// **CycloneDX 文書は加工せずそのまま受け取る。** 表示用の中間 schema を発明すると、
// 画面に出す値と情シスへ渡すファイルの正典が 2 つになる。ここにあるのは「文書 → 画面の
// 値」の純関数（導出）だけで、正典は文書 1 つに保つ。

import { invoke } from '@tauri-apps/api/core'
import type { DoggiesSbomComponent, DoggiesSbomDocument, DoggiesSbomProperty, DoggiesSbomRead } from './doggies'
import { spawnDoggies } from './doggies'
import { chooseSavePath } from './dialog'

export type { DoggiesSbomDocument, DoggiesSbomRead } from './doggies'

function runSbom(repoRoot: string): Promise<DoggiesSbomRead> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot,
      args: ['deps', 'sbom', '--json'],
      onEvent: (envelope) => {
        if (envelope.event === 'sbom_read') resolve(envelope.payload)
        else if (envelope.event === 'error') fail(new Error(envelope.payload.message))
      },
      onClose: () => reject(new Error('doggies deps sbom closed without emitting a result')),
      onError: fail,
    }).catch(fail)
  })
}

let cachedSbom: Promise<DoggiesSbomRead> | null = null

/** 同梱 SBOM を読み出す（メモ化）。失敗時はキャッシュを残さず再試行可能にする。 */
export function getSbom(repoRoot: string): Promise<DoggiesSbomRead> {
  if (!cachedSbom) {
    cachedSbom = runSbom(repoRoot).catch((e: unknown) => {
      cachedSbom = null
      throw e
    })
  }
  return cachedSbom
}

// --- 導出（純関数） --------------------------------------------------------

function prop(props: DoggiesSbomProperty[] | undefined, name: string): string | null {
  return props?.find((p) => p.name === name)?.value ?? null
}

/** SBOM が自分について申告している値。**「なし」でも出す**（限界の自己申告なので隠さない）。 */
export type SbomSummary = {
  name: string | null
  version: string | null
  commit: string | null
  /** `fat` / `slim`。同一 version で 2 種類の exe が出るため画面から判別できる必要がある（#1843 決定 10）。 */
  buildKind: string | null
  generatedAt: string | null
  unresolved: string | null
  licenseCoverage: string | null
  componentCount: number
}

export function summarizeSbom(doc: DoggiesSbomDocument): SbomSummary {
  const meta = doc.metadata ?? {}
  const app = meta.component ?? {}
  return {
    name: app.name ?? null,
    version: app.version ?? null,
    commit: prop(app.properties, 'doggies:commit'),
    buildKind: prop(app.properties, 'doggies:build-kind'),
    generatedAt: meta.timestamp ?? null,
    unresolved: prop(meta.properties, 'doggies:unresolved'),
    licenseCoverage: prop(meta.properties, 'doggies:license-coverage'),
    componentCount: doc.components?.length ?? 0,
  }
}

/** 画面の一覧 1 行。CycloneDX の component から表示に要る分だけを取り出した射影。 */
export type SbomRow = {
  name: string
  version: string
  ecosystem: string
  scope: string
  license: string
}

/** license が無い / 読めなかった component の表示。「MIT ではない」と区別できるようにする。 */
const UNKNOWN_LICENSE = '不明'

export function licenseLabel(component: DoggiesSbomComponent): string {
  const entry = component.licenses?.[0]
  if (!entry) return UNKNOWN_LICENSE
  return entry.expression ?? entry.license?.id ?? entry.license?.name ?? UNKNOWN_LICENSE
}

export function toRows(doc: DoggiesSbomDocument): SbomRow[] {
  return (doc.components ?? []).map((c) => ({
    name: c.name,
    version: c.version ?? '',
    ecosystem: prop(c.properties, 'doggies:ecosystem') ?? '',
    scope: c.scope ?? '',
    license: licenseLabel(c),
  }))
}

/** ADR 決定 13 の義務対象。expression（`MIT OR ... OR LGPL-2.1-or-later`）の中にも現れる。 */
const NOTABLE_LICENSE = /\b(LGPL|MPL)/i

export function isNotableLicense(license: string): boolean {
  return NOTABLE_LICENSE.test(license)
}

export type LicenseBucket = { license: string; count: number; notable: boolean }

/** ライセンス内訳を件数の多い順に返す（同数は綴り順で決定論にする）。 */
export function licenseBreakdown(rows: SbomRow[]): LicenseBucket[] {
  const counts = new Map<string, number>()
  for (const r of rows) counts.set(r.license, (counts.get(r.license) ?? 0) + 1)
  return [...counts.entries()]
    .map(([license, count]) => ({ license, count, notable: isNotableLicense(license) }))
    .sort((a, b) => b.count - a.count || a.license.localeCompare(b.license))
}

/** LGPL / MPL を含む component を個別に名指しする（件数だけでは義務の対象が分からない）。 */
export function notableComponents(rows: SbomRow[]): SbomRow[] {
  return rows
    .filter((r) => isNotableLicense(r.license))
    .sort((a, b) => a.license.localeCompare(b.license) || a.name.localeCompare(b.name))
}

/** 絞り込みに出す選択肢。実データに在る値だけを出す（静的な表を持たない）。 */
export function facetValues(rows: SbomRow[], key: 'scope' | 'ecosystem'): string[] {
  return [...new Set(rows.map((r) => r[key]).filter(Boolean))].sort()
}

export type SbomFilter = { scope?: string; ecosystem?: string; query?: string }

export function filterRows(rows: SbomRow[], filter: SbomFilter): SbomRow[] {
  const q = filter.query?.trim().toLowerCase() ?? ''
  return rows.filter((r) => {
    if (filter.scope && r.scope !== filter.scope) return false
    if (filter.ecosystem && r.ecosystem !== filter.ecosystem) return false
    if (q && !r.name.toLowerCase().includes(q) && !r.license.toLowerCase().includes(q)) return false
    return true
  })
}

// --- 保存 ------------------------------------------------------------------

/** 保存ダイアログの既定ファイル名。version / build-kind 入りで、複数保存しても取り違えない。 */
export function defaultExportName(summary: SbomSummary): string {
  const parts = ['sbom', summary.version, summary.buildKind].filter(Boolean)
  return `${parts.join('-')}.cdx.json`
}

/**
 * SBOM を利用者が選んだ場所へ保存する。保存したパスを返し、キャンセル時は null。
 *
 * **`<a download>` は Tauri webview で効かない**（#2052/#2094）ので、保存先はネイティブの
 * Save ダイアログで選ばせ、書き込みは Rust 側の `export_sbom` が**同梱ファイルの実体コピー**
 * として行う。webview が持っている値を書き戻すのではなく元ファイルを複製するので、情シスへ
 * 渡るのは配布物に載っているものとバイト単位で同じである。
 */
export async function exportSbom(sourcePath: string, defaultName: string): Promise<string | null> {
  const destPath = await chooseSavePath(defaultName, {
    title: uiMessage("SBOM の保存先を選択"),
    filter: { name: 'CycloneDX JSON', extensions: ['json'] },
  })
  if (!destPath) return null
  await invoke('export_sbom', { srcPath: sourcePath, destPath })
  return destPath
}

/** テスト専用: メモ化キャッシュをリセットする。 */
export const __testing = {
  resetSbomCache: () => {
    cachedSbom = null
  },
}
