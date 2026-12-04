import { useEffect, useState } from "react"
import { listOrgs } from "@/lib/orgs"
import { REPO_ROOT } from "@/lib/repoRoot"

export type OrgChoices = {
  /** 選べる所属（既定の所属を除く）と、付けた表示名（無ければ null）。 */
  options: { id: string; name: string | null }[]
  /** 既定の所属に付けた表示名（無ければ null）。 */
  defaultName: string | null
}

const EMPTY: OrgChoices = { options: [], defaultName: null }

/**
 * 作成・取り込み画面の所属の候補（#3149 → #3166）。案件の一覧から組み立てず、CLI の所属の一覧
 * （`doggies org list --json`）を受け取る。案件が 0 件の所属も候補に出る。`enabled` の間だけ読む
 * （ダイアログを開いたとき）。読めなければ候補なしで、自由入力はそのまま使える。
 */
export function useOrgChoices(enabled: boolean): OrgChoices {
  const [choices, setChoices] = useState<OrgChoices>(EMPTY)
  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    listOrgs(REPO_ROOT)
      .then((orgs) => {
        if (cancelled) return
        setChoices({
          options: orgs.filter((org) => !org.is_default).map((org) => ({ id: org.org_id, name: org.name })),
          defaultName: orgs.find((org) => org.is_default)?.name ?? null,
        })
      })
      .catch(() => {
        if (!cancelled) setChoices(EMPTY)
      })
    return () => { cancelled = true }
  }, [enabled])
  return choices
}
