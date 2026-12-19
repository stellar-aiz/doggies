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

/** ホームのセクションを縦に並べる。セクションの間隔（gap-8）は、セクション内の間隔（HomeJob の space-y-3）の 2 倍以上にする（Issue #329）。 */
export function HomeJobs({ hidden, children }: { hidden?: boolean; children: ReactNode }) {
  return <div hidden={hidden} className="flex flex-col gap-8">{children}</div>
}

/**
 * やりたいこと 1 つ分のセクション。見出しの下に、何のための場所かを 1 文で書く（Issue #329）。
 * 直前も HomeJob のときだけ、セクション間の余白の中央に本文幅の線を引き、大項目の切れ目を示す。
 * 見出しの下には線を引かず、見出し・説明・中身をひとまとまりに見せる（Issue #363）。
 */
export function HomeJob({ title, intro, children }: { title: string; intro: string; children: ReactNode }) {
  return <section aria-label={title} data-home-job=""
    className="relative space-y-3 [[data-home-job]+&]:before:absolute [[data-home-job]+&]:before:inset-x-0 [[data-home-job]+&]:before:-top-4 [[data-home-job]+&]:before:h-px [[data-home-job]+&]:before:-translate-y-1/2 [[data-home-job]+&]:before:bg-muted-foreground/50">
    <header className="space-y-0.5 pb-2">
      <h3 className="text-base font-semibold">{title}</h3>
      <p className="text-xs text-muted-foreground">{intro}</p>
    </header>
    {children}
  </section>
}
