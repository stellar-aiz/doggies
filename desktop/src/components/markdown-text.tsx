import { Children, Fragment, type ReactNode } from "react"
import ReactMarkdown, { type Components } from "react-markdown"
import remarkGfm from "remark-gfm"
import { ProjectPathLink } from "@/components/project-path-link"
import { ProjectImageThumbnail } from "@/components/project-image"
import { isImagePath, splitProjectPaths, wholeProjectPath } from "@/lib/project-paths"

function PathLink({ path, label }: { path: string; label?: string }) {
  return <ProjectPathLink path={path} label={label} />
}

// 本文中のプロジェクト相対パスをリンクへ差し替える（#1953）。react-markdown が渡す children は
// 文字列と要素の混在なので、文字列だけを分割して要素はそのまま通す。`<a>` の中身は既にリンク
// なので呼ばない（リンクの入れ子を作らない）。
function linkifyPaths(children: ReactNode): ReactNode {
  return Children.map(children, (child, i) => {
    if (typeof child !== "string") return child
    const segments = splitProjectPaths(child)
    if (segments.length === 1 && segments[0].path === undefined) return child
    return segments.map((seg, j) => (
      <Fragment key={`${i}-${j}`}>{seg.path ? <PathLink path={seg.path} /> : seg.text}</Fragment>
    ))
  })
}

// `[パス](パス)` の形で書かれた保存先（#2861）。宛先がプロジェクト相対パスそのものなら
// ProjectPathLink で描く。相対パスのままの `<a>` はウェブビューでどこも指さず、押しても開かない。
// react-markdown は日本語の宛先を `%E8%AD%B0…` に変換して渡すので、元の文字へ戻してから判定する。
// 判定は宛先の全体で行う（末尾の `/`  を認める。#3628）。表示は宛先の表記のまま。
function decodedHref(href: string | undefined): string | null {
  if (!href) return null
  let decoded = href
  try {
    decoded = decodeURI(href)
  } catch {
    // 不正なエンコードは原文のまま判定する（パスでなければ素の <a> に落ちる）。
  }
  return decoded
}

// 画像の宛先は明示されているため、本文のパス検出と違い標準フォルダに限らない。
// 最終的な封じ込めとリンクの拒否は Rust 側の read_project_image が担う。
function imageProjectPath(src: string | undefined): string | null {
  if (!src || /[?#]/.test(src)) return null
  let path: string
  try {
    path = decodeURIComponent(src)
  } catch {
    return null
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(path) || path.startsWith("/") || path.includes("\\")) return null
  if (path.split("/").some((part) => !part || part === "." || part === "..")) return null
  return isImagePath(path) ? path : null
}

// **モジュールスコープに固定する（#2027）。** react-markdown は `components` の値をそのまま
// コンポーネント型として createElement へ渡すので、render の中でリテラル生成すると再描画の
// たびに型 identity が変わり、React が「別の型」と見なして描画済みサブツリーを丸ごと
// unmount → remount する。返答文の中に state を持つ部品（ProjectPathLink のプレビュー開閉・
// ドロップダウン）を置いた #1953 以降、これは「打鍵しただけでプレビューが無言で閉じる」と
// いう形で表に出た。renderer はどれも props をクロージャに閉じ込めていない（linkifyPaths も
// 純関数）ので、そのまま巻き上げられる。
const REMARK_PLUGINS = [remarkGfm]

const COMPONENTS: Components = {
  h1: ({ children }) => <h1 className="text-lg font-semibold mt-3 mb-1">{children}</h1>,
  h2: ({ children }) => <h2 className="text-base font-semibold mt-3 mb-1">{children}</h2>,
  h3: ({ children }) => <h3 className="text-sm font-semibold mt-2 mb-1">{children}</h3>,
  p: ({ children }) => <p className="my-1">{linkifyPaths(children)}</p>,
  ul: ({ children }) => <ul className="my-1 list-disc pl-5 space-y-0.5">{children}</ul>,
  ol: ({ children }) => <ol className="my-1 list-decimal pl-5 space-y-0.5">{children}</ol>,
  a: ({ children, href }) => {
    const label = decodedHref(href)
    const path = label && wholeProjectPath(label)
    if (label && path) return <PathLink path={path} label={label} />
    return (
      <a href={href} target="_blank" rel="noreferrer" className="text-primary underline underline-offset-2">
        {children}
      </a>
    )
  },
  code: ({ className, children }) => {
    const isBlock = /language-/.test(className ?? "")
    if (isBlock) {
      return (
        <code className="block overflow-x-auto rounded-md bg-foreground/90 p-3 text-xs text-background">
          {children}
        </code>
      )
    }
    // 素の本文と違い、インライン code は中身が丸ごと 1 パスであることが多い
    // （skill が「保存先: `3_Work/.../plan.md`」と書く規約。#1953）。フォルダの末尾の `/` は表記ごと残す（#3628）。
    const only = Children.toArray(children)
    const text = only.length === 1 && typeof only[0] === "string" ? only[0] : null
    const path = text && wholeProjectPath(text)
    if (text && path) return <PathLink path={path} label={text} />
    return <code className="rounded bg-muted px-1 py-0.5 text-xs font-medium">{children}</code>
  },
  pre: ({ children }) => <pre className="my-2">{children}</pre>,
  table: ({ children }) => (
    <div className="my-2 overflow-x-auto">
      <table className="w-full border-collapse text-xs">{children}</table>
    </div>
  ),
  th: ({ children }) => <th className="border border-border bg-muted px-2 py-1 text-left font-semibold">{children}</th>,
  li: ({ children }) => <li>{linkifyPaths(children)}</li>,
  td: ({ children }) => <td className="border border-border px-2 py-1">{linkifyPaths(children)}</td>,
  // 画像記法は project ルート相対の画像パスだけを描く。外部 URL は表示しただけで
  // 外へ取りに行き、URL に載せた情報が送られてしまう（CSP は無効）ので <img> を出さずリンクにする。
  // ファイル相対のパスは解決しないので alt テキストだけにする。
  img: ({ src, alt }) => {
    const path = imageProjectPath(src)
    if (path) return <ProjectImageThumbnail relPath={path} alt={alt} />
    if (typeof src === "string" && /^https?:/i.test(src)) {
      return (
        <a href={src} target="_blank" rel="noreferrer" className="text-primary underline underline-offset-2">
          {alt || src}
        </a>
      )
    }
    return <span>{alt}</span>
  },
  blockquote: ({ children }) => (
    <blockquote className="my-2 border-l-2 border-border pl-3 text-muted-foreground">{children}</blockquote>
  ),
}

// アシスタントメッセージのマークダウン描画。yagura の markdown-text.tsx 相当を最小構成で再現。
export function MarkdownText({ children }: { children: string }) {
  return (
    <div className="space-y-2 text-sm leading-relaxed">
      <ReactMarkdown remarkPlugins={REMARK_PLUGINS} components={COMPONENTS}>
        {children}
      </ReactMarkdown>
    </div>
  )
}
