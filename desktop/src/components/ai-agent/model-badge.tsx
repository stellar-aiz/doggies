import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
// エージェントヘッダーに置く「使用モデル」表示バッジ（#1259・表示専用）。
//
// doggies core（`models list`）が返す実効モデルをそのまま見せるだけで、選択・変更は
// 一切行わない。単一モデルの犬は「Opus」、stage で使い分ける犬は「Opus ほか」を出し、
// バッジを押すと stage 別の内訳ポップオーバーを開く。モデル構成は 1 セッション中変わらない
// ため getModels 側でメモ化され、ヘッダーを開き直しても再取得は走らない。

import { useEffect, useState } from "react"

import type { AgentKind } from "@/components/ai-agent/agents"
import { AGENT_DOG_ID } from "@/components/ai-agent/agents"
import { Badge } from "@/components/ui/badge"
import { Popover, PopoverContent, PopoverHeader, PopoverTitle, PopoverTrigger } from "@/components/ui/popover"
import type { DoggiesModelEntry } from "@/lib/models"
import { getModels, subscribeModelsInvalidation } from "@/lib/models"
import { REPO_ROOT } from "@/lib/repoRoot"

// stage id（`{dog}-{stage}`）→ 人間可読ラベル。CLI は stage id しか返さないので、
// 表示名は desktop 側（唯一の顔）で与える。未知の stage は raw をそのまま出す。
const STAGE_LABELS: Record<string, string> = {
  "shepherd-pre-meeting": "pre-meeting",
  "shepherd-post-meeting": "post-meeting",
  "shepherd-lead": "会議準備",
  "shepherd-doctor": "セットアップ診断",
  "shepherd-doctor-github-issue": "診断 Issue 起票",
  "husky-chat": "チャット",
  "doberman-reframe": "文脈メンテ",
}

/** モデル alias を人間可読名にする（`opus` → `Opus`）。 */
function humanizeModel(model: string | null): string {
  if (!model) return "-"
  if (!["opus", "sonnet", "haiku", "fable"].includes(model)) return model
  return model.charAt(0).toUpperCase() + model.slice(1)
}

/** 犬全体を代表する 1 行サマリ。使い分けがあれば「ほか」を添える。 */
function summarize(entries: DoggiesModelEntry[]): string {
  const distinct = [...new Set(entries.map((e) => e.model).filter((m): m is string => !!m))]
  const hasDefault = entries.some((e) => !e.model)
  if (distinct.length === 0) return "-"
  const primary = humanizeModel(distinct[0])
  return distinct.length > 1 || hasDefault ? uiT("{{value0}} ほか", { value0: primary }) : primary
}

export function ModelBadge({ agent }: { agent: AgentKind }) {
  useUiTranslation()
  const dogId = AGENT_DOG_ID[agent]
  const [entries, setEntries] = useState<DoggiesModelEntry[] | null>(null)

  useEffect(() => {
    let alive = true
    let request = 0
    const load = () => {
      const current = ++request
      getModels(REPO_ROOT)
        .then((all) => {
          if (alive && current === request) setEntries(all.filter((e) => e.dog === dogId))
        })
        // 取得失敗はヘッダーを壊さないよう黙って表示しない（表示専用・任意情報）。
        .catch(() => {
          if (alive && current === request) setEntries([])
        })
    }
    load()
    const unsubscribe = subscribeModelsInvalidation(load)
    return () => {
      alive = false
      unsubscribe()
    }
  }, [dogId])

  if (!entries || entries.length === 0) return null

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={uiT("使用モデルの内訳を表示")}
        >
          <Badge variant="secondary" className="cursor-pointer font-normal">
            {summarize(entries)}
          </Badge>
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-64">
        <PopoverHeader>
          <PopoverTitle>{uiT("使用モデル")}</PopoverTitle>
        </PopoverHeader>
        <dl className="mt-2 grid grid-cols-[1fr_auto] gap-x-4 gap-y-1.5 text-sm">
          {entries.map((e) => (
            <div key={`${e.dog}-${e.stage}`} className="col-span-2 grid grid-cols-subgrid items-baseline">
              <dt className="text-muted-foreground">{STAGE_LABELS[`${e.dog}-${e.stage}`] ? uiT(STAGE_LABELS[`${e.dog}-${e.stage}`]) : e.stage}</dt>
              <dd className="min-w-0 break-all text-right">
                {humanizeModel(e.model)}
              </dd>
            </div>
          ))}
        </dl>
      </PopoverContent>
    </Popover>
  )
}
