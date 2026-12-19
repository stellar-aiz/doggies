import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Fragment, useState } from "react"
import { Check, ChevronDown, ChevronRight, Eye, FileText, Loader2, Pencil, Save, type LucideIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { MarkdownText } from "@/components/markdown-text"
import { stripFrontmatter } from "@/lib/markdown-frontmatter"

// 作業支援AI の生成物（INDEX.md・ルーチン指示書など）を表示する編集可能ドキュメントカード。
// ファイル名ヘッダ + プレビュー（MarkdownText で描画）⇄ 編集（行番号付きの raw Markdown）のトグル。
//
// 既定は折りたたみ。onOpen を渡した一覧ではヘッダから共通ダイアログを開く（#2813）。
// 1 ターンが .md を複数枚返しても全開カードが縦に積み上がらないようにする。
// ダイアログ内は defaultOpen で展開し、ランチャーの確認表示は defaultOpen + onOpen で
// 本文を残しながらファイル名からダイアログを開く。
// 開閉でチャットのスクロールは動かさない（#1416 の契約。scrollIntoView /
// scrollTop をこのカードに書かない）。
//
// **本文は controlled**（#1918）。かつては markdown prop を useState の初期値として取り込んで
// いたが、マウント後の prop 変化を無視するため「保存して開き直すと保存前の本文が出る」
// 「別プロジェクトの本文を上書きする」を生んだ。本文と保存状態はファイルに属する状態なので
// 所有者（useProjectFile）が持ち、カードは自分に属する状態（open / editing）だけを持つ。
// controlled / uncontrolled の二重モードは持たない。
//
// onSave を渡すと「編集」ボタンが出る（#1113 → #1466 で「onSave が無ければ編集させない」に強化）。
// 保存先の無い表示で編集させると、書いた内容が黙って消えるため。

export type DocSaveState = { status: "idle" | "saving" | "saved" | "error"; error?: string }

/**
 * 本文と保存の制御一式。所有者側の hook が返し、カードへスプレッドで渡す。
 * `<MarkdownDoc filename={…} {...useProjectFile(dir, rel)} />`
 */
export type MarkdownDocBody = {
  value: string
  onChange: (md: string) => void
  /** 保存先が無いカードは undefined（編集ボタンを出さない）。 */
  onSave?: () => void
  saveState: DocSaveState
}

const IDLE: DocSaveState = { status: "idle" }

// 行番号・行の複製・textarea で同じ組版を使う。折り返し位置がずれると番号が別の行を指す。
const EDITOR_TEXT = "font-mono text-xs leading-relaxed whitespace-pre-wrap break-words"

/**
 * 左端に論理行の番号を出す raw Markdown 編集欄（#2280）。
 *
 * 各行の不可視の複製を grid の 1 行ずつに置き、同じ行に番号を並べるので、折り返しで行が
 * 伸びても番号は行頭に揃う。textarea は複製の列に重ねて高さを追随させる（内部スクロールが
 * 無いので番号とのスクロール同期も要らない）。末尾の 1fr 行は短い文書でも編集領域を保つ余白。
 */
function LineNumberedEditor({ value, onChange }: { value: string; onChange: (md: string) => void }) {
  const lines = value.split("\n")
  return (
    <div
      className="grid min-h-80 w-full min-w-0 grid-cols-[max-content_minmax(0,1fr)] gap-x-3"
      style={{ gridTemplateRows: `repeat(${lines.length}, auto) 1fr` }}
    >
      {lines.map((line, i) => (
        <Fragment key={i}>
          {/* textarea が第 2 列を全行占有するため、番号と複製は自動配置にせず重なり先を明示する（#2295）。 */}
          <span
            aria-hidden
            data-testid="line-number"
            style={{ gridColumn: 1, gridRow: i + 1 }}
            className={`${EDITOR_TEXT} text-right text-muted-foreground/60 tabular-nums select-none`}
          >
            {i + 1}
          </span>
          {/* 空行も 1 行分の高さを持たせる */}
          <div
            aria-hidden
            data-testid="line-mirror"
            style={{ gridColumn: 2, gridRow: i + 1 }}
            className={`${EDITOR_TEXT} invisible min-w-0`}
          >
            {line || "\u200b"}
          </div>
        </Fragment>
      ))}
      <textarea
        value={value}
        onChange={(e) => onChange(e.target.value)}
        spellCheck={false}
        style={{ gridColumn: 2, gridRow: `1 / span ${lines.length + 1}` }}
        className={`${EDITOR_TEXT} w-full min-w-0 resize-none overflow-hidden border-0 bg-transparent p-0 text-foreground outline-none`}
      />
    </div>
  )
}

export function MarkdownDoc({
  filename,
  caption,
  value,
  onChange,
  onSave,
  saveState = IDLE,
  defaultOpen = false,
  onOpen,
  icon: Icon = FileText,
}: {
  filename: string
  /** 名前の下に小さく添える 1 行（呼び名で並べるカードの、実際のファイル名など）。 */
  caption?: string
  value: string
  /** 編集させるなら必須（onSave と対で渡す）。表示専用のカードは省略できる。 */
  onChange?: (md: string) => void
  onSave?: () => void
  saveState?: DocSaveState
  defaultOpen?: boolean
  /** 一覧カードでは本文を展開せず、共通プレビューを開く。 */
  onOpen?: () => void
  /** 名前の左のアイコン。1 ファイルでないもの（記憶の一覧など）だけが差し替える。 */
  icon?: LucideIcon
}) {
  useUiTranslation()
  const [open, setOpen] = useState(defaultOpen)
  const [editing, setEditing] = useState(false)

  // 折りたたんだまま編集モードに入っても何も見えないので、編集開始は展開を伴う。
  // 逆に編集中に折りたたんでも編集内容は保持する（本文の持ち主は所有者側の hook なので、
  // このカードが畳まれても書きかけは消えない）。
  const toggleEditing = () => {
    if (!editing) setOpen(true)
    setEditing((v) => !v)
  }

  return (
    <div className="rounded-lg border border-border">
      {/* ファイル名（クリックで開閉）+ （保存）+ プレビュー/編集トグル */}
      <div className="flex items-center justify-between gap-2 px-3 py-2">
        <button
          type="button"
          onClick={onOpen ?? (() => setOpen((v) => !v))}
          aria-expanded={onOpen ? undefined : open}
          className="flex min-w-0 flex-1 items-center gap-2 text-left text-sm font-medium text-foreground"
        >
          {onOpen ? null : open ? (
            <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
          ) : (
            <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
          )}
          <Icon className="size-4 shrink-0 text-muted-foreground" />
          <span className="flex min-w-0 flex-col">
            <span className="truncate">{filename}</span>
            {caption && <span className="truncate text-xs font-normal text-muted-foreground">{caption}</span>}
          </span>
        </button>
        <div className="flex shrink-0 items-center gap-1.5">
          {!onOpen && onSave && editing && (
            <Button
              variant="ghost"
              size="sm"
              onClick={onSave}
              disabled={saveState.status === "saving"}
              className="h-7 gap-1.5 text-xs"
            >
              {saveState.status === "saving" ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  {uiT("保存中…")}</>
              ) : saveState.status === "saved" ? (
                <>
                  <Check className="size-3.5 text-emerald-500" />
                  {uiT("保存しました")}</>
              ) : (
                <>
                  <Save className="size-3.5" />
                  {uiT("保存")}</>
              )}
            </Button>
          )}
          {!onOpen && onSave && (
            <Button variant="ghost" size="sm" onClick={toggleEditing} className="h-7 gap-1.5 text-xs">
              {editing ? (
                <>
                  <Eye className="size-3.5" />
                  {uiT("プレビュー")}</>
              ) : (
                <>
                  <Pencil className="size-3.5" />
                  {uiT("編集")}</>
              )}
            </Button>
          )}
        </div>
      </div>

      {/* 本体: 編集（raw Markdown）⇄ プレビュー（描画）。折りたたみ中は描画しない。 */}
      {open && (!onOpen || defaultOpen) && (
        <div className="border-t border-border px-3 py-2">
          {editing ? (
            <>
              <LineNumberedEditor value={value} onChange={(md) => onChange?.(md)} />
              {saveState.status === "error" && (
                <p className="mt-1 text-xs text-destructive">{uiT("保存に失敗しました:") + " "}{saveState.error}</p>
              )}
            </>
          ) : (
            <MarkdownText>{stripFrontmatter(value)}</MarkdownText>
          )}
        </div>
      )}
    </div>
  )
}
