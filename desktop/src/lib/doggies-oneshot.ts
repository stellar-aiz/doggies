// doggies CLI を 1 回 spawn して、envelope を 1 つ受けて Promise を決着させる骨格（#2455）。
//
// plugin list / project settings get・set / project bind list・approve が同じ形を持っていたので
// ここに集める。各 lib はコマンドの引数と「どの envelope を結果とみなすか」だけを書く。
// JSONL の行分割・パースと stderr の applog（`void appendAppLog(...).catch(() => {})`）は
// 共有 spawn 層（spawnDoggies）が担う。ここはその上の Promise アダプタだけ。

import { spawnDoggies, type DoggiesEnvelope } from './doggies'

/** `pick` の返し方。`value` で resolve、`error` で reject、`undefined` は「この envelope は無関係」。 */
export type OneShotStep<T> = { value: T } | { error: Error } | undefined

/**
 * `args` で doggies を 1 回起動する。`error` イベントは reject、`pick` が結果を返した時点で settle。
 * 結果なしに close したら `closedMessage` で reject。
 *
 * `pick` は throw しない（spawnDoggies の行パースの try/catch に飲まれる）。reject したいときは
 * `{ error }` を返す。`stdinLine` は argv に載せたくない値（secret 等）を子へ 1 行で渡す。`cwd` は
 * project の中で叩く必要がある verb（`doggies tool <plugin>:<name>`）のためで、他は省く。
 */
export function spawnOneShot<T>(
  repoRoot: string,
  args: string[],
  closedMessage: string,
  pick: (envelope: DoggiesEnvelope) => OneShotStep<T>,
  options: { stdinLine?: string; cwd?: string } = {},
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      repoRoot,
      args,
      secretCapabilities: [],
      stdinLine: options.stdinLine,
      cwd: options.cwd,
      onEvent: (envelope) => {
        const step = pick(envelope)
        if (step && 'value' in step) resolve(step.value)
        else if (step) reject(step.error)
        else if (envelope.event === 'error') fail(new Error(envelope.payload.message))
      },
      onClose: () => reject(new Error(closedMessage)),
      onError: fail,
    }).catch(fail)
  })
}

/**
 * 「`ok` の event で resolve、`refused` の event は payload.reason で reject」の一発実行（bind / tool の管理コマンドの形）。
 * `read` は ok の payload から値を取り出す（省けば undefined）。
 */
export function spawnOneShotEvent<T = void>(
  repoRoot: string,
  args: string[],
  events: { ok: string; refused: string },
  read?: (payload: Record<string, unknown>) => T,
  options: { cwd?: string } = {},
): Promise<T> {
  return spawnOneShot<T>(
    repoRoot,
    args,
    `doggies ${args.join(' ')} closed without emitting ${events.ok}`,
    (envelope) => {
      const payload = envelope.payload as Record<string, unknown>
      if (envelope.event === events.ok) return { value: (read ? read(payload) : undefined) as T }
      if (envelope.event === events.refused) return { error: new Error(String(payload.reason ?? events.refused)) }
      return undefined
    },
    options,
  )
}

