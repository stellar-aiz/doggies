// 利用の許諾（activation key file）の起動ラッパー。
//
// 求めるのは fat のビルドだけ（lib/build-channel.ts の isFatBuild）。検証・置き場・ファイルの形は CLI
// （`doggies activation`）が持ち、desktop は表示と、ファイルを選ぶ操作だけを持つ。

import { resolveResource } from '@tauri-apps/api/path'
import { appendAppLog } from './app-log'
import { spawnOneShot } from './doggies-oneshot'
import type { ActivationStatus } from './doggies'

export type { ActivationCheck, ActivationStatus } from './doggies'

// `args` は `--json` まで含めて呼び出し側が書く。`--` の後ろはすべてファイル名として読まれるので、
// option をここで後ろに足さない（足すと CLI が引数の誤りで終わり、結果が返らない）。
function run(repoRoot: string, args: string[]): Promise<ActivationStatus> {
  return spawnOneShot(repoRoot, ['activation', ...args], 'doggies activation closed without a result',
    (envelope) => (envelope.event === 'activation_status' ? { value: envelope.payload } : undefined))
}

/** 置き場のファイルを確かめる。許諾が無いとき（`allowed: false`）も結果として返す。 */
export function runActivationStatus(repoRoot: string): Promise<ActivationStatus> {
  return run(repoRoot, ['status', '--json'])
}

/** 利用者が選んだファイルを読み込み、確かめ直した結果を返す。読み込んだファイルの結果は `imported`。 */
export function runActivationImport(repoRoot: string, file: string): Promise<ActivationStatus> {
  return run(repoRoot, ['import', '--json', '--', file])
}

/** fat のインストーラが同梱する依存パックの場所（tauri.fat.conf.json の resources）。 */
export function bundledDepsPackDir(): Promise<string> {
  return resolveResource('deps-pack')
}

/**
 * 許諾の画面の出来事を applog に残す。CLI が結果を返した確認は CLI が RunLog（~/.doggies/logs/activation/）に残すので、
 * ここは画面の遷移と、CLI が結果を返さずに終わった失敗だけ。アカウントの値は残さない。
 */
export function recordActivation(phase: string, detail: string): void {
  void appendAppLog(`[activation] ${phase}: ${detail}`).catch(() => {})
}
