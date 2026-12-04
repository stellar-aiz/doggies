import { useState } from "react"
import { ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { translate as uiT } from "@/lib/i18n"
import type { DobermanTrackProposal } from "@/lib/doberman"

export function DobermanTrackProposals({ proposals }: { proposals: DobermanTrackProposal[] }) {
  const [expanded, setExpanded] = useState(false)
  const reviewReasons = {
    no_hits: uiT("該当する資料がありません"),
    same_hits: uiT("これらの探し方で見つかる資料が同じです"),
    unavailable: uiT("詳細を表示できません"),
  }
  return (
    <div className="px-4 pb-2">
      <Button variant="ghost" size="sm" className="text-muted-foreground" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>
        <ChevronRight className={expanded ? "rotate-90" : undefined} />
        {uiT("探し方の候補と見直しを見る")}
      </Button>
      {expanded && <ul className="mt-1 divide-y rounded-md border">
        {proposals.map(proposal => (
          <li key={proposal.id} className="space-y-1 break-words px-3 py-2 text-sm">
            {proposal.kind === "candidate" ? <>
              <p className="font-medium">{proposal.title}</p>
              <p>{proposal.request}</p>
              <p className="text-xs text-muted-foreground">
                {proposal.first && proposal.last
                  ? uiT("{{first}}〜{{last}} の会話 {{count}} 件", { count: proposal.count, first: proposal.first, last: proposal.last })
                  : uiT("根拠となる会話 {{count}} 件", { count: proposal.count })}
              </p>
            </> : <>
              {!!proposal.titles.length && <p className="font-medium">{proposal.titles.join(" / ")}</p>}
              <p className="text-xs text-muted-foreground">
                {reviewReasons[proposal.kind]}
              </p>
            </>}
          </li>
        ))}
      </ul>}
    </div>
  )
}
