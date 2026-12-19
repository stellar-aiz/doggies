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

/**
 * ホームのセクションを縦に並べる。セクションの間隔（32px）は、セクション内の間隔（HomeJob の space-y-3）の 2 倍以上にする（Issue #329）。
 * 間隔と大項目の区切り線はここだけで決める。lead（確認依頼）は先頭に置いて線を引かず、HomeJob 同士の間だけ、
 * 余白の中央に本文幅の 1px 線を引く。余白 15.5px・線 1px・余白 15.5px で、間隔を lead との間と同じ 32px に保つ（Issue #363）。
 */
export function HomeJobs({ hidden, lead, children }: { hidden?: boolean; lead?: ReactNode; children: ReactNode }) {
  return <div hidden={hidden} className="flex flex-col gap-8">
    {lead}
    <div className="divide-y divide-muted-foreground/50 *:py-[15.5px] *:first:pt-0 *:last:pb-0">{children}</div>
  </div>
}

/** やりたいこと 1 つ分のセクション。見出しの下に、何のための場所かを 1 文で書く（Issue #329）。見出しの下に線は引かない（Issue #363）。 */
export function HomeJob({ title, intro, children }: { title: string; intro: string; children: ReactNode }) {
  return <section aria-label={title} className="space-y-3">
    <header className="space-y-0.5 pb-2">
      <h3 className="text-base font-semibold">{title}</h3>
      <p className="text-xs text-muted-foreground">{intro}</p>
    </header>
    {children}
  </section>
}
