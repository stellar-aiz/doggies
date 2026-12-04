// プロジェクト配下のファイル読み書きと議事録一覧（#1134 で lib/shepherd.ts から移設）。
// 議事録は shepherd が書き husky が読む（#1134）ため、特定の犬に紐づかない
// 中立モジュールとして置く。

import { invoke } from '@tauri-apps/api/core'
import { extensionOf, IMAGE_MIME, MINUTES_ROOT, workPathCandidates } from './project-paths'
import { DirListError, listProjectDir, listTree, type DirEntry, type TreeNode } from './tree'

/** `1_Communication/Minutes/` 配下の議事録 1 件。 */
export type MinutesEntry = {
  /** ファイル名（例: `20260707_定例会議.md`）。 */
  name: string
  /** プロジェクトルート相対パス。`readProjectFile` にそのまま渡す。 */
  relPath: string
}

const MINUTES_DIR = ['1_Communication', 'Minutes'] as const
const MINUTES_INDEX = `${MINUTES_DIR.join('/')}/INDEX.md`

/**
 * `1_Communication/Minutes/` とその下位フォルダの議事録を新しい順に返す。
 * ファイル名が `YYYYMMDD_{slug}.md`（shepherd post-meeting の命名規約）なので
 * 名前の降順 = 日付の新しい順になる。
 */
export async function listMinutes(options: { repoRoot: string; projectDir: string }): Promise<MinutesEntry[]> {
  const tree = await listTree(options)
  let nodes = tree
  for (const dir of MINUTES_DIR) {
    nodes = nodes.find((n) => n.type === 'folder' && n.name === dir)?.children ?? []
  }
  const minutes: MinutesEntry[] = []
  function collect(children: TreeNode[], parent: string) {
    for (const node of children) {
      if (node.name.startsWith('.')) continue
      const relPath = `${parent}/${node.name}`
      if (node.type === 'folder') collect(node.children ?? [], relPath)
      // `Minutes/` 直下の目次（doberman patrol が作る）は議事録ではない（#3223）。
      else if (node.name.endsWith('.md') && relPath !== MINUTES_INDEX) minutes.push({ name: node.name, relPath })
    }
  }
  collect(nodes, MINUTES_DIR.join('/'))
  return minutes.sort((a, b) => b.name.localeCompare(a.name) || a.relPath.localeCompare(b.relPath))
}

/** 議事録フォルダ 1 つの直下。`folders` は下位フォルダのプロジェクト相対パス。どちらも新しい順。 */
export type MinutesDirView = { folders: string[]; minutes: MinutesEntry[] }

/**
 * `listProjectDir` の 1 フォルダ分を、議事録の一覧の形に絞る（#3636）。隠しファイル・.md 以外・
 * `Minutes/` 直下の目次は落とす。名前が `YYYYMMDD_…`・`YYYYMM`・`YYYY` なので降順 = 新しい順。
 */
export function minutesDirView(relPath: string, entries: DirEntry[]): MinutesDirView {
  const folders: string[] = []
  const minutes: MinutesEntry[] = []
  for (const entry of entries) {
    if (entry.name.startsWith('.')) continue
    const childPath = `${relPath}/${entry.name}`
    if (entry.type === 'folder') folders.push(childPath)
    else if (entry.name.endsWith('.md') && childPath !== MINUTES_INDEX) minutes.push({ name: entry.name, relPath: childPath })
  }
  folders.sort((a, b) => b.localeCompare(a))
  minutes.sort((a, b) => b.name.localeCompare(a.name))
  return { folders, minutes }
}

/** `Minutes/` 配下のフォルダ 1 つの直下を列挙する。右ツリーと同じ `listProjectDir` を使う（#3636）。 */
export async function listMinutesDir(projectDir: string, relPath: string): Promise<MinutesDirView> {
  const listing = await listProjectDir(projectDir, relPath)
  return minutesDirView(relPath, listing.entries)
}

// 移動先を探す深さの上限（Minutes/YYYY/MM/ の下まで）。整理の仕方が増えても全体の列挙にはしない。
const MINUTES_SEARCH_DEPTH = 4
// 読むフォルダ数の上限。project 内へのリンクが循環・分岐しても列挙が膨らまないようにする。
const MINUTES_SEARCH_MAX_DIRS = 200

/** 探索が上限（深さ・フォルダ数）で打ち切られ、候補の全体を確かめられなかった。 */
export class MinutesSearchIncompleteError extends Error {
  readonly reason: 'depth_limit' | 'folder_limit'
  constructor(reason: 'depth_limit' | 'folder_limit') {
    super(`minutes search incomplete: ${reason}`)
    this.reason = reason
  }
}

/**
 * 開いた議事録が不在だったときに、同じ名前の議事録を `Minutes/` の中だけで探す（#3636）。
 * 見つかったものをすべて返し、どれを開くか（一意のときだけ）は呼び出し側が決める。
 * どこか 1 フォルダでも読めなければ投げる: 読めなかったフォルダに本物があるかもしれないので、
 * 一部の結果で「一意」と判断しない。
 */
export async function findMinutesByName(projectDir: string, name: string): Promise<MinutesEntry[]> {
  const found: MinutesEntry[] = []
  let level = [MINUTES_ROOT]
  let visited = 0
  for (let depth = 0; depth < MINUTES_SEARCH_DEPTH && level.length > 0; depth += 1) {
    let views: MinutesDirView[]
    try {
      views = await Promise.all(level.map((rel) => listMinutesDir(projectDir, rel)))
    } catch (error) {
      // 置き場ごと無いなら候補は 0 件（削除）。途中のフォルダの不在は読めなかったとして扱う。
      if (depth === 0 && error instanceof DirListError && error.kind === 'missing') return []
      throw error
    }
    found.push(...views.flatMap((view) => view.minutes.filter((entry) => entry.name === name)))
    level = views.flatMap((view) => view.folders)
    visited += views.length
    // 打ち切りの後ろに本物があるかもしれない。一部の結果で「一意」としないため、不完全として投げる。
    if (level.length > 0 && visited + level.length > MINUTES_SEARCH_MAX_DIRS) {
      throw new MinutesSearchIncompleteError('folder_limit')
    }
  }
  // 上限の深さまで読んでもまだ下位フォルダがある（深い整理・project 内リンクによる循環を含む）。
  if (level.length > 0) throw new MinutesSearchIncompleteError('depth_limit')
  return found
}

/**
 * プロジェクト配下のテキストファイルを読む（read-only）。Rust 側 `read_project_file` が
 * canonicalize + 封じ込め検証を行い、project 外へのパス脱出を拒否する。
 */
export function readProjectFile(projectDir: string, relPath: string): Promise<string> {
  return invoke('read_project_file', { projectDir, relPath })
}

/**
 * プロジェクト配下の画像を読む（read-only、#2962）。Rust 側 `read_project_image` が拡張子・
 * サイズ上限・封じ込めを検証し、生バイト列を返す。失敗は `ProjectFileFailure` で reject する。
 */
export async function readProjectImage(projectDir: string, relPath: string): Promise<Blob> {
  const bytes: ArrayBuffer = await invoke('read_project_image', { projectDir, relPath })
  // 拡張子は Rust 側が許可したものだけが通ってくる。
  return new Blob([bytes], { type: IMAGE_MIME[extensionOf(relPath)] })
}

/**
 * 共通の画面（#3140）に表示するテキスト・PDF の生バイト列を読む。Rust 側 `read_project_preview` が
 * 拡張子・大きさの上限（テキスト 5MB、PDF 20MB）・封じ込めを検証する。テキストの文字コードは画面側で変換する。
 */
export async function readProjectPreview(projectDir: string, relPath: string): Promise<ArrayBuffer> {
  return invoke('read_project_preview', { projectDir, relPath })
}

/**
 * プロジェクト配下のファイルを OS の既定のアプリで開く（#3140）。Rust 側 `open_project_file` が封じ込めと
 * 拡張子の許可リストを確かめてから渡す。失敗は `ProjectFileFailure` で reject する（`open` は OS が開けなかった）。
 */
export function openProjectFile(projectDir: string, relPath: string): Promise<void> {
  return invoke('open_project_file', { projectDir, relPath })
}

export type EditRead ={ status: 'ready'; text: string } | { status: 'missing' }
export type ExpectedFile = { status: 'ready'; text: string } | { status: 'missing' }
export type ProjectFileFailure = { kind: string; message: string }

export function readProjectFileForEdit(projectDir: string, relPath: string): Promise<EditRead> {
  return invoke('read_project_file_for_edit', { projectDir, relPath })
}

export function fileFailure(error: unknown): ProjectFileFailure {
  if (error && typeof error === 'object' && 'kind' in error && 'message' in error &&
      typeof error.kind === 'string' && typeof error.message === 'string') return error as ProjectFileFailure
  return { kind: 'unknown', message: error instanceof Error ? error.message : String(error) }
}

/**
 * プロジェクト配下のテキストファイルを書く。Rust 側 `write_project_file` が read と同じ
 * 封じ込め検証を行い（`..` / 絶対パス / symlink 経由の脱出を拒否）、対象ファイルだけが
 * 未作成なら作成してから書く。`expected` は編集開始時の本文／不在で、
 * 保存境界で現在の状態と照合する。
 */
export function writeProjectFile(projectDir: string, relPath: string, contents: string, expected: ExpectedFile): Promise<void> {
  return invoke('write_project_file', { projectDir, relPath, contents, expected })
}

/** `base` 配下なら相対パスを、配下でなければ null を返す（純粋な字句比較）。 */
function relativeUnder(base: string, absPath: string): string | null {
  const prefix = base.endsWith('/') ? base : `${base}/`
  return absPath.startsWith(prefix) ? absPath.slice(prefix.length) : null
}

/**
 * 絶対パスを projectDir 相対へ直す（上の read/write primitive は相対パスを取り、Rust が封じ込めを検証する）。
 *
 * 突き合わせる 2 系統のパスは正規化状態が揃っていない: projectDir はレジストリ
 * （`~/.doggies/config/projects.json`）に登録された文字列そのままだが、絶対パス側は doggies CLI が
 * `Path.resolve()` して出したもの（`gate_requested.request_path` 等）で symlink が解けている。
 * macOS の `/tmp` は `/private/tmp` への symlink なので、`/tmp` 配下にプロジェクトを置くと必ず食い違う
 * （UAT の fixture HOME がまさにこれ。#1455）。外部ボリューム・同期フォルダ経由のパスでも起きる。
 *
 * かつては不一致時に**絶対パスをそのまま返して**いたため、Rust の封じ込めチェックが（正しく）それを
 * 弾いて `path escapes project directory` になり、原因が UI から辿れなかった。ここでは
 * (1) 素の prefix で一致すればそのまま返し（通常パスは IPC を挟まない）、(2) 不一致なら projectDir を
 * OS に canonicalize させて実体で照合し直し（webview に realpath が無いので Rust に解かせる）、
 * (3) それでも配下でなければ**明示的に失敗させる**。壊れたパスを下流へ黙って渡さないことが眼目
 * （バグは呼び出し元ではなく、ここで表に出す）。
 */
export async function toProjectRelative(projectDir: string, absPath: string): Promise<string> {
  const rel = relativeUnder(projectDir, absPath)
  if (rel !== null) return rel
  const canonical: string = await invoke('canonicalize_project_dir', { projectDir })
  const relCanonical = relativeUnder(canonical, absPath)
  if (relCanonical !== null) return relCanonical
  throw new Error(`path is not under the project directory: ${absPath} (projectDir=${projectDir})`)
}

/** 移動できる作業ファイルだけ、存在する候補を選ぶ。失敗の表示は通常の読み取り・開く処理に委ねる。 */
export async function resolveWorkFile(projectDir: string, relPath: string): Promise<string> {
  const candidates = workPathCandidates(relPath)
  if (candidates.length === 1) return relPath
  for (const candidate of candidates) {
    try {
      if (await invoke<boolean>('project_entry_exists', { projectDir, relPath: candidate })) return candidate
    } catch {
      // 権限など不在以外の失敗を、別のファイルへのフォールバックで隠さない。
      return candidate
    }
  }
  return relPath
}

/**
 * 作業のパスを、移った先も含めて順に試す（#3308）。`attempt` が最初に成功した場所とその値を返し、どこでも
 * 失敗したら元のパスでの失敗を投げる（「見つからない」の扱いは呼び出し側が今までどおり決める）。
 * 候補は `workPathCandidates` が名前の日付から決める最大 3 つだけで、フォルダは探索しない。
 */
export async function tryWorkPlaces<T>(relPath: string, attempt: (path: string) => Promise<T>): Promise<{ path: string; value: T }> {
  let first: unknown = undefined
  const candidates = workPathCandidates(relPath)
  for (const [index, path] of candidates.entries()) {
    try {
      return { path, value: await attempt(path) }
    } catch (error) {
      if (index === 0) first = error
    }
  }
  throw first
}
