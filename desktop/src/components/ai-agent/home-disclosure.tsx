import { useState, type ReactNode } from "react"
import { ChevronRight } from "lucide-react"
import { cn } from "@/lib/utils"

/**
 * ホームの開閉はこの 1 種類（Issue #329）。行全体がボタンで、右端に閉じたままでも読める状況（summary）を出せる。
 * 中身は見出しの文字より右へ字下げし、縦線で受ける。開いている間だけ子をマウントし、読み取りの寿命を項目ごとに分ける（#321）。
 */
export function HomeDisclosure({ label, summary, children }: { label: string; summary?: ReactNode; children: ReactNode }) {
  const [expanded, setExpanded] = useState(false)
  return <section aria-label={label}>
    <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
      className="flex w-full items-center gap-2 rounded-md py-2 text-left text-sm font-medium hover:bg-muted/50">
      <ChevronRight aria-hidden="true" className={cn("size-4 shrink-0 text-muted-foreground transition-transform", expanded && "rotate-90")} />
      <span>{label}</span>
      {summary && <span className="ml-auto text-right text-xs font-normal text-muted-foreground">{summary}</span>}
    </button>
    {expanded && <div className="mb-2 ml-2 space-y-2 border-l-2 pl-4 text-sm">{children}</div>}
  </section>
}
