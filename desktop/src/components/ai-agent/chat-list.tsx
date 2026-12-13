import type { ReactNode } from "react"
import { ChevronDown, ChevronRight, Loader2, MessageSquare, MoreHorizontal, Plus } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { Button } from "@/components/ui/button"
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuTrigger } from "@/components/ui/context-menu"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { PaneFrame, PaneToggle, PaneViewport } from "@/components/ui/pane"
import { cn } from "@/lib/utils"

/**
 * 会話一覧のペイン（作成ボタン・閉じるボタン・行の置き場）。開閉の判定と行の並びは画面が持つ。
 * 横スクロール（#1731）は PaneViewport が持つ。
 */
export function ChatList({ createLabel, onCreate, createDisabled, toggleTitle, navLabel, children }: {
  createLabel: string
  onCreate: () => void
  createDisabled?: boolean
  toggleTitle: string
  /** 指定すると一覧を nav として出す。 */
  navLabel?: string
  children: ReactNode
}) {
  return (
    <PaneFrame paneId="session-list" className="border-r border-border">
      <div className="flex items-center gap-1 p-2">
        <Button variant="outline" size="sm" disabled={createDisabled} onClick={onCreate} className="flex-1 justify-start gap-2 text-xs">
          <Plus className="h-4 w-4" />
          {createLabel}</Button>
        <PaneToggle paneId="session-list" className="h-8 w-8 shrink-0" title={toggleTitle} />
      </div>
      <PaneViewport paneId="session-list" className="px-2 pb-2" {...(navLabel ? { as: "nav" as const, "aria-label": navLabel } : {})}>
        {children}
      </PaneViewport>
    </PaneFrame>
  )
}

/**
 * 会話一覧の折りたたみ見出し（#173 の年月まとめ）。閉じている間は中身を描かない。開閉は画面が持つ。
 */
export function ChatGroup({ label, count, open, onOpenChange, nested, children }: {
  label: string
  count: number
  open: boolean
  onOpenChange: (open: boolean) => void
  /** 年の下の月のように、見出しの中に置く見出し。 */
  nested?: boolean
  children: ReactNode
}) {
  useUiTranslation()
  const Chevron = open ? ChevronDown : ChevronRight
  return (
    <section aria-label={label} className={cn(nested && "pl-3")}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => onOpenChange(!open)}
        className="flex w-full items-center gap-1 rounded-md px-1 py-1.5 text-left text-xs font-medium text-muted-foreground hover:bg-accent/50"
      >
        <Chevron className="size-3.5 shrink-0" aria-hidden="true" />
        <span>{label}</span>
        <span className="ml-auto pr-1 tabular-nums">{count}</span>
      </button>
      {open && <div>{children}</div>}
    </section>
  )
}

type MenuKind = "context" | "dropdown"

export interface ChatRowMenu {
  /** メニュー項目。… ボタンと右クリックで同じ項目を出すため、項目の部品を受け取って返す。 */
  items: (Item: typeof DropdownMenuItem | typeof ContextMenuItem) => ReactNode
  /** 開閉を画面が持つときだけ渡す（Husky は他の操作と排他にしている）。渡さなければ部品が持つ。 */
  open?: MenuKind | null
  onOpenChange?: (kind: MenuKind, open: boolean) => void
}

/** 会話一覧の 1 行。メニューを渡すと、… ボタンと右クリックの両方で開く。 */
export function ChatRow({ title, selected, running, statusLabel, onSelect, menu }: {
  title: string
  selected: boolean
  running?: boolean
  statusLabel?: string
  onSelect: () => void
  menu?: ChatRowMenu
}) {
  useUiTranslation()
  const selectButton = (
    <button
      type="button"
      aria-current={selected ? "page" : undefined}
      aria-label={statusLabel ? `${title} ${statusLabel}` : undefined}
      onClick={onSelect}
      className={cn(
        "flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-xs",
        selected ? "bg-accent font-medium text-foreground" : "text-muted-foreground hover:bg-accent/50"
      )}
      title={title}
    >
      {running ? <Loader2 className="h-4 w-4 shrink-0 animate-spin" /> : <MessageSquare className="h-4 w-4 shrink-0 opacity-70" />}
      <span className="min-w-0 truncate">{title}</span>
      {statusLabel && <span className="ml-auto shrink-0 text-muted-foreground">{statusLabel}</span>}
    </button>
  )
  if (!menu) return <div className="group flex items-center">{selectButton}</div>
  const controlled = menu.onOpenChange !== undefined
  const openOf = (kind: MenuKind) => (controlled ? menu.open === kind : undefined)
  const changeOf = (kind: MenuKind) => (open: boolean) => menu.onOpenChange?.(kind, open)
  return (
    <ContextMenu open={openOf("context")} onOpenChange={controlled ? changeOf("context") : undefined}>
      <DropdownMenu open={openOf("dropdown")} onOpenChange={controlled ? changeOf("dropdown") : undefined}>
        <ContextMenuTrigger asChild onContextMenu={(event) => event.stopPropagation()}>
          <div className="group flex items-center">
            {selectButton}
            {/* 横スクロール中も操作は右端に残す。非表示時は背後のタイトル操作を遮らない。 */}
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                aria-label={uiT("{{value0}}のメニュー", { value0: title })}
                className={cn(
                  "sticky right-0 z-10 shrink-0 rounded p-1 opacity-0 pointer-events-none group-hover:opacity-100 group-hover:pointer-events-auto group-focus-within:opacity-100 group-focus-within:pointer-events-auto data-[state=open]:opacity-100 data-[state=open]:pointer-events-auto",
                  selected ? "bg-accent" : "bg-background"
                )}
              >
                <MoreHorizontal className="size-4" />
              </button>
            </DropdownMenuTrigger>
          </div>
        </ContextMenuTrigger>
        {/* Portal を Trigger の外に置き、menu 内イベントが行の座標取得へ戻らないようにする。 */}
        <DropdownMenuContent side="right" align="start">{menu.items(DropdownMenuItem)}</DropdownMenuContent>
      </DropdownMenu>
      <ContextMenuContent>{menu.items(ContextMenuItem)}</ContextMenuContent>
    </ContextMenu>
  )
}
