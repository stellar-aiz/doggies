import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Paperclip, X } from "lucide-react"
import { basename, cn } from "@/lib/utils"

// 右ツリーで選択したパスの添付チップ列（📎 + ファイル名 + ✕）。ランチャーカード 3 種と
// コンポーザーに同一マークアップがコピーされていたのを共通化した（#1296）。ピル列のみを
// 描画する presentational component で、空状態の表示やパスのバリデーションは呼び出し側に残す。
export function SelectedPathChips({
  paths,
  onRemove,
  removeLabel = "選択から外す",
  className,
}: {
  paths: string[]
  onRemove: (path: string) => void
  // ✕ ボタンの aria-label 動詞。「{basename} を{removeLabel}」と組み立てる。
  removeLabel?: string
  className?: string
}) {
  useUiTranslation()
  return (
    <div className={cn("flex flex-wrap gap-1.5", className)}>
      {paths.map((p) => (
        <span
          key={p}
          title={p}
          className="inline-flex max-w-[16rem] items-center gap-1 rounded-full border border-border bg-background px-2.5 py-1 text-xs text-foreground"
        >
          <Paperclip className="size-3 shrink-0 text-muted-foreground" />
          <span className="truncate">{basename(p)}</span>
          <button
            type="button"
            onClick={() => onRemove(p)}
            aria-label={uiT("{{value0}} を{{value1}}", { value0: basename(p), value1: uiT(removeLabel) })}
            className="shrink-0 rounded-full text-muted-foreground hover:text-foreground"
          >
            <X className="size-3" />
          </button>
        </span>
      ))}
    </div>
  )
}
