import { useState, type ReactNode } from "react"
import { ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"

/** 開いている間だけ子をマウントし、読み取りの寿命を項目ごとに分ける。 */
export function HomeDisclosure({ label, children }: { label: string; children: ReactNode }) {
  const [expanded, setExpanded] = useState(false)
  return <section aria-label={label}>
    <Button variant="ghost" size="sm" className="-ml-2 text-muted-foreground" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      <ChevronRight className={expanded ? "rotate-90 transition-transform" : "transition-transform"} />
      {label}
    </Button>
    {expanded && children}
  </section>
}
