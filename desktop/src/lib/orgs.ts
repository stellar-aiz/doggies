// 所属（org）の一覧の起動ラッパー（#3166）。作成・取り込み画面の所属の候補が使う。

import { spawnOneShot } from './doggies-oneshot'
import type { DoggiesOrg } from './doggies'

/** 所属の一覧（既定の所属は常に先頭）。 */
export function listOrgs(repoRoot: string): Promise<DoggiesOrg[]> {
  return spawnOneShot(repoRoot, ['org', 'list', '--json'], 'doggies org list closed without emitting orgs_listed',
    (envelope) => (envelope.event === 'orgs_listed' ? { value: envelope.payload.orgs } : undefined))
}
