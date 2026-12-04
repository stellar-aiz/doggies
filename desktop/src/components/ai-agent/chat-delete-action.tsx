import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Trash2 } from "lucide-react"
import type { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import type { ContextMenuItem } from "@/components/ui/context-menu"

// 会話一覧の行メニュー（… と右クリック）で削除の表示・拒否理由を共有する。実行時の再確認は呼び出し側が持つ。
export function ChatDeleteAction({ Item, disabledReason, onSelect }: {
  Item: typeof DropdownMenuItem | typeof ContextMenuItem
  disabledReason: string | null
  onSelect: () => void
}) {
  useUiTranslation()
  return (
    <>
      <Item variant="destructive" disabled={disabledReason !== null} onSelect={onSelect}>
        <Trash2 />{uiT("削除")}</Item>
      {disabledReason && <p className="max-w-64 px-2 py-1.5 text-xs text-muted-foreground">
        {uiT(disabledReason)}
      </p>}
    </>
  )
}
