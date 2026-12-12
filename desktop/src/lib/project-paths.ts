// AI の返答文に書かれたプロジェクト相対パスを見つける純関数（#1953）。
//
// 成果物の提示は「ターン前後の FS 差分」から「AI が返答文に書いたパス」へ移した。差分方式は
// そのターンが何を作ったかを推測するため、並走・外部ツール・CLI 直叩きで他人の変更を自分の
// 成果として表示していた（#1792）。ここで検出するのは返答文の文字列だけなので、出典は
// 常に「その返答を書いた AI 自身」であり、誤帰属が起こり得ない。
//
// 実在確認はしない（描画時にディスクを叩かない）。クリックされて初めて読む / 開くので、
// 存在しないパスは操作時に「見つかりません」へ落ちる。

// プロジェクトの標準フォルダ（`core/schema/standard_folders.json` が正本）。
// 相対パスの起点になり得るのはこの 6 つだけなので、ここから始まるトークンだけを候補にする。
// フォルダが増えたら両方へ足す（desktop から JSON を読むと実行時依存が増えるため写しを持つ）。
const STANDARD_DIRS = [
  '0_KeyContext',
  '1_Communication',
  '2_Data',
  '3_Work',
  '8_SubProject',
  '9_FinalOutput',
] as const

// パスに含めない文字。空白のほか、日本語の文末・囲み記号を除く。これを外すと
// 「`3_Work/x/plan.md`を更新しました」の `を` までパスに飲み込む。
const STOP_CHARS = '\\s`"\'<>|*?()[\\]{}、。，．・「」『』（）【】〔〕：；！？,;:!'

// 直前が英数・`/`・`.`・`-` でないこと（URL `https://x/3_Work/a.md` の途中や
// `my3_Work/...` を拾わないため）。JS の lookbehind は Safari 16.4+ / WKWebView で使える。
const PATH_RE = new RegExp(`(?<![\\w/.-])(?:${STANDARD_DIRS.join('|')})/[^${STOP_CHARS}]+`, 'g')

// 末尾に付きやすい句読点を落とす（`.../plan.md.` や `.../v1/` の閉じ記号）。
const TRAILING_RE = /[.,:;/]+$/

// 日本語は分かち書きしないので「`3_Work/t/v1/plan.md`を更新しました」のように区切り無しで
// 地の文が続く。拡張子の直後から非 ASCII が始まったら、そこがパスの終わりだとみなして切る
// （フォルダ名・ファイル名に日本語は使えるが、拡張子の直後に日本語が続くことは無い）。
// 逆に「`3_Work/売上.csv分析`」のようなファイル名は切られてしまうが、実在しない綴りなので許容する。
const EXT_BOUNDARY_RE = /\.[A-Za-z0-9]{1,10}(?=\P{ASCII})/u

/** 描画用の断片。`path` を持つものがリンクになり、持たないものは素のテキスト。 */
/** 議事録の置き場（プロジェクト相対）。シェパードの左一覧はここから下を階層で見せる（#3636）。 */
export const MINUTES_ROOT = '1_Communication/Minutes'

export type PathSegment = { text: string; path?: string }

/**
 * テキストを「素のテキスト」と「プロジェクト相対パス」の断片列へ分割する。
 *
 * パスを含まないテキストは `[{ text }]` の 1 要素で返るので、呼び出し側は結果を
 * そのまま並べればよい（分岐を持たない）。
 */
export function splitProjectPaths(text: string): PathSegment[] {
  const segments: PathSegment[] = []
  let cursor = 0
  for (const match of text.matchAll(PATH_RE)) {
    const raw = match[0]
    const boundary = EXT_BOUNDARY_RE.exec(raw)
    const path = (boundary ? raw.slice(0, boundary.index + boundary[0].length) : raw).replace(TRAILING_RE, '')
    // 標準フォルダ名だけが残った（`3_Work/` 等）なら、指す先が無いのでリンクにしない。
    if (!path.includes('/')) continue
    const start = match.index
    if (start > cursor) segments.push({ text: text.slice(cursor, start) })
    segments.push({ text: path, path })
    cursor = start + path.length
  }
  if (cursor < text.length) segments.push({ text: text.slice(cursor) })
  return segments
}

// 範囲が明示された文字列（リンクの宛先・インライン code・画像の宛先）で、開く先にしないもの:
// スキーム（`https:` 等）、`\\`、`?`・`#`（URL の続き）、改行と制御文字。
const EXPLICIT_REJECT_RE = /^[a-z][a-z0-9+.-]*:|[\\?#\p{Cc}]/iu
// 作業名の規則 `folder_name_problem` は末尾のドット・空白を作らない。`.`・`..` もこれで落ちる。
const TRAILING_DOT_OR_SPACE_RE = /[.\s]$/u
const STANDARD_DIR_SET: ReadonlySet<string> = new Set(STANDARD_DIRS)

/**
 * 範囲が明示された文字列を、プロジェクトの中の相対パスとして `/` で区切った各部分にする。
 * スキーム・先頭の `/`・空・`.`・`..` の部分を含むものは null。地の文の切り出し規則は当てない（Issue #143）。
 * プロジェクトの外へ出ないことの最終的な確認は、開くときに Rust 側が担う。
 */
function explicitRelativeParts(path: string): string[] | null {
  if (EXPLICIT_REJECT_RE.test(path)) return null
  const parts = path.split('/')
  return parts.some((part) => !part || part === '.' || part === '..') ? null : parts
}

/**
 * インライン code・リンクの宛先のように、テキスト全体が 1 つのパスなら、その開く先を返す（#3628）。
 * フォルダを示す末尾の `/` は 1 つだけ外し、有無どちらでも同じ開く先にする。表示の表記は呼び出し側が保つ。
 * 標準フォルダで始まり、どの部分も末尾がドット・空白でなければ、全角の括弧・中黒・空白を含んでもパスとみなす（Issue #143）。
 */
export function wholeProjectPath(text: string): string | null {
  const path = text.endsWith('/') ? text.slice(0, -1) : text
  const parts = explicitRelativeParts(path)
  if (!parts || parts.length < 2 || !STANDARD_DIR_SET.has(parts[0])) return null
  return parts.some((part) => TRAILING_DOT_OR_SPACE_RE.test(part)) ? null : path
}

// アプリ内で描ける画像（#2962）の拡張子 → MIME。TS 側の唯一の一覧で、Rust 側
// `read_project_image` の `IMAGE_EXTENSIONS` と揃える。
export const IMAGE_MIME: Readonly<Record<string, string>> = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp' }

/** 拡張子（小文字、ドット無し）。無ければ空文字。 */
export function extensionOf(path: string): string {
  const name = path.slice(path.lastIndexOf('/') + 1)
  const dot = name.lastIndexOf('.')
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : ''
}

/** プレビュー・サムネイルを出せる画像のパスか（拡張子だけで判定し、ディスクは見ない）。 */
export function isImagePath(path: string): boolean {
  return Object.hasOwn(IMAGE_MIME, extensionOf(path))
}

/**
 * Markdown リンクの宛先（`[名前](宛先)`）が開く先なら、表示の表記と開く先を返す（#2861）。
 * react-markdown は日本語の宛先を `%E8%AD%B0…` に変換して渡すので、元の文字へ戻してから判定する。
 * 不正なエンコードは原文のまま判定する（パスでなければ素の `<a>` に落ちる）。判定は宛先の全体で行う（#3628）。
 */
export function linkProjectPath(href: string | undefined): { label: string; path: string } | null {
  if (!href) return null
  let label = href
  try {
    label = decodeURI(href)
  } catch {
    // 原文のまま判定する。
  }
  const path = wholeProjectPath(label)
  return path ? { label, path } : null
}

/**
 * 画像記法の宛先（`![alt](宛先)`）が描ける画像なら、その開く先を返す（#2962）。
 * 宛先は明示されているため、本文のパス検出と違い標準フォルダに限らない。
 * 最終的な封じ込めとリンクの拒否は Rust 側の read_project_image が担う。
 */
export function imageProjectPath(src: string | undefined): string | null {
  if (!src || /[?#]/.test(src)) return null
  let path: string
  try {
    path = decodeURIComponent(src)
  } catch {
    return null
  }
  return explicitRelativeParts(path) && isImagePath(path) ? path : null
}

/**
 * ファイルをクリックしたときの共通の画面（#3140）で、中身の欄に何を出すか。
 * - markdown: 今の .md のプレビュー（編集・保存を含む）
 * - image: 今の画像のプレビュー
 * - text: テキストを表示（文字コードを選べる）
 * - pdf: WebView の標準の PDF 表示
 * - notice: 案内だけ（HTML・PowerPoint・Excel。中身はアプリ内で描かない）
 */
export type FileView = 'markdown' | 'image' | 'text' | 'pdf' | 'notice'

export type FileKind = {
  view: FileView
  /** 「既定のアプリで開く」を出すか。Rust 側 `open_project_file` の `OPENABLE_EXTENSIONS` と揃える（テストで照合）。 */
  openWithApp: boolean
  /** クリックしたとき: 共通の画面を開く（preview）か、画面を出さずに既定のアプリで開く（open）か。 */
  onClick: 'preview' | 'open'
}

const kind = (view: FileView, openWithApp = true, onClick: FileKind['onClick'] = 'preview'): FileKind => ({ view, openWithApp, onClick })

/**
 * 種類ごとの動きの表（#3140）。ツリー・返答文のパスのリンク・共通の画面のボタンは、すべてここを見る。
 * 対象は doggies が作るファイルの拡張子だけで、表にない拡張子はクリックしても何もしない。
 * text・pdf の行は Rust 側 `read_project_preview` の一覧と揃える（テストで照合）。
 *
 * `html`・`htm` は #2806 で「クリックですぐ既定のブラウザで開く」と決めたものを、共通の画面を
 * いったん開く形に変えた。戻すときは、この 2 行の onClick を 'open' にするだけでよい。
 * `py` は既定のアプリで開くと実行されうるので、「既定のアプリで開く」を出さない。
 */
export const FILE_KINDS: Readonly<Record<string, FileKind>> = {
  md: kind('markdown'),
  png: kind('image'),
  jpg: kind('image'),
  jpeg: kind('image'),
  webp: kind('image'),
  txt: kind('text'),
  csv: kind('text'),
  json: kind('text'),
  py: kind('text', false),
  html: kind('notice'),
  htm: kind('notice'),
  pdf: kind('pdf'),
  pptx: kind('notice'),
  xlsx: kind('notice'),
}

/**
 * 表にある種類なら、その動き。無ければ null（クリックしても何もしない）。
 * 名前が `~$` で始まるファイルは、Office がファイルを開いている間に作る一時ファイル（`~$資料.pptx` など）で、
 * 開いても中身が無く Office がエラーを出すため、表にない種類と同じく何もしない（#3140）。
 */
export function fileKindOf(path: string): FileKind | null {
  if (path.slice(path.lastIndexOf('/') + 1).startsWith('~$')) return null
  const ext = extensionOf(path)
  return Object.hasOwn(FILE_KINDS, ext) ? FILE_KINDS[ext] : null
}

// `3_Work/<YYYYMMDD_…>/…`（日付で始まる作業フォルダの中）。Doberman が先月以前の作業を
// `3_Work/YYYYMM/`（今年）・`3_Work/YYYY/YYYYMM/`（去年以前）の下へ同じ名前のまま移す（#3308）。
const WORK_PATH_RE = /^3_Work\/((\d{4})(\d{2})(\d{2})_[^/]+)(\/.*)?$/

/**
 * 過去の返答に書かれた作業のパスの、今ありうる場所（試す順）。元のパス、名前の日付の月のフォルダ、年・月の
 * フォルダの順で、日付で始まらない・日付が正しくないパスは元のパスだけ。移動は今年か去年かで行き先が変わり、
 * 月のフォルダは年が明けると年のフォルダの下へ繰り上がるので、今日の日付によらず両方を返す。探索はしない。
 */
export function workPathCandidates(path: string): string[] {
  const match = WORK_PATH_RE.exec(path)
  if (!match) return [path]
  const [, name, year, month, day, rest = ""] = match
  const date = new Date(Date.UTC(Number(year), Number(month) - 1, Number(day)))
  if (date.getUTCFullYear() !== Number(year) || date.getUTCMonth() !== Number(month) - 1 || date.getUTCDate() !== Number(day)) return [path]
  return [path, `3_Work/${year}${month}/${name}${rest}`, `3_Work/${year}/${year}${month}/${name}${rest}`]
}
