// turn の途中で犬が host の道具を動かしてよい事前の許可（#2451）と、人が host 道具を直接動かす口（#2441）の
// spawn と parse（#2716）。許可の単位は `(project, <plugin>:<tool>, 引数の先頭)` で、desktop は引数の意味を知らない。
// 承認はダイアログで取ってから `--yes` を付けて spawn する（PR #2672 の契約）。状態は components 側が持つ。

import { spawnOneShotEvent } from './doggies-oneshot'
import { isRecord, strings } from './json-guards'

/** `project tool list --json` の `grants`: `"<plugin>:<tool>"` → 許可した引数の先頭の一覧。 */
export type ToolGrants = Record<string, string[][]>

/** host 道具の答え（`tool_result` の payload）。`ok: false` でも道具は動いた（失敗の理由は message）。 */
export type ToolResult = { ok: boolean; message: string; outputs: Record<string, unknown> }

/** 道具の指し方 `<plugin>:<tool>`（許可の台帳のキーであり、`doggies tool` の第 1 引数）。 */
export const toolSpec = (plugin: string, tool: string): string => `${plugin}:${tool}`

/** `tool_grants_listed` の payload を読む。型の崩れた項目は捨てる。 */
export function parseToolGrants(payload: unknown): ToolGrants {
  if (!isRecord(payload) || !isRecord(payload.grants)) return {}
  const out: ToolGrants = {}
  for (const [spec, prefixes] of Object.entries(payload.grants)) {
    if (!Array.isArray(prefixes)) continue
    out[spec] = prefixes.filter(Array.isArray).map(strings)
  }
  return out
}

/** ある plugin の許可を、引数の先頭ごとにまとめる（表示用。spec は昇順）。 */
export function grantsForPlugin(grants: ToolGrants, plugin: string): { prefix: string[]; specs: string[] }[] {
  const byPrefix = new Map<string, { prefix: string[]; specs: string[] }>()
  for (const [spec, prefixes] of Object.entries(grants)) {
    if (!spec.startsWith(`${plugin}:`)) continue
    for (const prefix of prefixes) {
      const k = prefix.join('\0')
      const row = byPrefix.get(k) ?? { prefix, specs: [] }
      row.specs.push(spec)
      byPrefix.set(k, row)
    }
  }
  return [...byPrefix.values()].map((row) => ({ ...row, specs: [...row.specs].sort() }))
}

/** project の許可の一覧。 */
export function listToolGrants(repoRoot: string, projectDir: string): Promise<ToolGrants> {
  const args = ['project', 'tool', 'list', projectDir, '--json']
  return spawnOneShotEvent(repoRoot, args, { ok: 'tool_grants_listed', refused: 'tool_grant_refused' }, parseToolGrants)
}

/** 道具 1 つを、引数の先頭 `prefix` に限って許可する（利用者がダイアログで承認した後にだけ呼ぶ。`--yes` は DIR より前）。 */
export function allowTool(repoRoot: string, projectDir: string, spec: string, prefix: string[]): Promise<void> {
  const args = ['project', 'tool', 'allow', '--yes', projectDir, spec, ...prefix]
  return spawnOneShotEvent(repoRoot, args, { ok: 'tool_granted', refused: 'tool_grant_refused' })
}

/** 許可 1 行（道具 × 引数の先頭）を取り消す。無ければ reject。 */
export function revokeTool(repoRoot: string, projectDir: string, spec: string, prefix: string[]): Promise<void> {
  const args = ['project', 'tool', 'revoke', projectDir, spec, ...prefix]
  return spawnOneShotEvent(repoRoot, args, { ok: 'tool_grant_revoked', refused: 'tool_grant_refused' })
}

/** `doggies tool <plugin>:<tool> --yes <args>` の argv（確認ダイアログにそのまま見せる。`--yes` は道具名の直後）。 */
export function pluginToolArgs(spec: string, args: string[]): string[] {
  return ['tool', spec, '--yes', ...args]
}

/**
 * host 道具を利用者の権限で直接動かす。cwd は project（core は cwd が project であることを要求する）。
 * 起動しなかった（`tool_refused`）ときは reject、動いて失敗したときは `ok: false` の結果で resolve。
 */
export function invokePluginTool(repoRoot: string, projectDir: string, spec: string, args: string[]): Promise<ToolResult> {
  return spawnOneShotEvent(
    repoRoot,
    pluginToolArgs(spec, args),
    { ok: 'tool_result', refused: 'tool_refused' },
    (payload) => ({
      ok: payload.ok === true,
      message: typeof payload.message === 'string' ? payload.message : '',
      outputs: isRecord(payload.outputs) ? payload.outputs : {},
    }),
    { cwd: projectDir },
  )
}
