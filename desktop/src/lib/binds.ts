// project 設定の plugins.*.bind（plugin の道具が置いた作業ツリー）の承認（#2442）。
//
// 承認は turn の外で取る。desktop は project の husky を開いたときに `doggies project bind list --json`
// で未承認の bind を取り、ダイアログで聞いて `doggies project bind approve --yes` を spawn する。turn の host は
// 承認を聞かず、未承認があれば preflight_warning で知らせるだけ（意思決定 3）。
//
// 状態は components 側（BindApproveDialog）が持つ。ここは spawn と parse だけ。

import { spawnOneShot } from './doggies-oneshot'

/** `doggies project bind list --json` の 1 行（`binds_listed` の payload）。 */
export type BindResolution = {
  projectDir: string
  opened: string[]
  pending: string[]
  /** `pending` と同じ並びの正準パス（実際に開く場所。宣言と違えば symlink）。 */
  pendingResolved: string[]
  refused: { path: string; reason: string }[]
  warnings: string[]
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [])

/** `binds_listed` の payload を読む。型の崩れた項目は捨てる。 */
export function parseBindResolution(payload: unknown): BindResolution {
  if (!isRecord(payload)) return { projectDir: '', opened: [], pending: [], pendingResolved: [], refused: [], warnings: [] }
  const refused = Array.isArray(payload.refused)
    ? payload.refused.filter(isRecord).map((r) => ({ path: String(r.path ?? ''), reason: String(r.reason ?? '') }))
    : []
  return {
    projectDir: typeof payload.project_dir === 'string' ? payload.project_dir : '',
    opened: strings(payload.opened),
    pending: strings(payload.pending),
    pendingResolved: strings(payload.pending_resolved),
    refused,
    warnings: strings(payload.warnings),
  }
}

function runOneShot(repoRoot: string, args: string[], event: string): Promise<unknown> {
  return spawnOneShot(repoRoot, args, `doggies ${args.join(' ')} closed without emitting ${event}`, (envelope) => {
    if (envelope.event === event) return { value: envelope.payload }
    if (envelope.event === 'bind_refused') return { error: new Error(envelope.payload.reason || 'bind_refused') }
    return undefined
  })
}

/** project の bind の判定（opened / pending / refused / warnings）を取る。 */
export async function listBinds(repoRoot: string, projectDir: string): Promise<BindResolution> {
  return parseBindResolution(await runOneShot(repoRoot, ['project', 'bind', 'list', projectDir, '--json'], 'binds_listed'))
}

/** `project bind approve --yes` の argv（利用者がダイアログで押した後にだけ組む。`--yes` が「確認は取った」の宣言。#2659）。 */
export function approveBindArgs(projectDir: string, path: string): string[] {
  return ['project', 'bind', 'approve', '--yes', projectDir, path]
}

/** bind を 1 つ承認する（利用者がダイアログで押した後に呼ぶ）。拒否は reject。 */
export async function approveBind(repoRoot: string, projectDir: string, path: string): Promise<void> {
  await runOneShot(repoRoot, approveBindArgs(projectDir, path), 'bind_approved')
}
