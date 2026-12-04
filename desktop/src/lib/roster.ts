// 名簿の取り込みの起動ラッパー（#3621）。
//
// 名簿のフォルダ（利用者の同期フォルダにある members.md と partners/）から、選んだ人を案件の
// 0_KeyContext/team.md へ取り込む。名簿の読み方・team.md の作り方・置き換えの規則は CLI
// （`doggies roster import`）が持ち、desktop は入力と表示だけを持つ。一覧は `--dry-run` が返す。

import { appendAppLog } from './app-log'
import { spawnOneShot } from './doggies-oneshot'
import type { RosterImport } from './doggies'

export type { RosterBundle, RosterImport } from './doggies'

/**
 * 名簿のフォルダから案件へ取り込む。`dryRun` は書かずに、束と人の一覧・選択・今の team.md と同じか違うかを返す。
 * `only` は一覧が返す key（人）か unit（人を持たない束）。省くと、team.md があれば前回と同じ人、無ければ全員。
 * `yes` は今の team.md と違うときに置き換える。
 * CLI が拒んだとき（`result: "failed"`）も結果として返す（理由と、読めたところまでの一覧を画面に出すため）。
 */
export function runRosterImport(
  repoRoot: string,
  projectDir: string,
  rosterDir: string,
  options: { only?: string[]; dryRun?: boolean; yes?: boolean } = {},
): Promise<RosterImport> {
  const args = ['roster', 'import', '--json', '--dir', projectDir,
    ...(options.dryRun ? ['--dry-run'] : []), ...(options.yes ? ['--yes'] : []),
    ...(options.only ?? []).flatMap((key) => ['--only', key]), '--', rosterDir]
  return spawnOneShot(repoRoot, args, 'doggies roster import closed without a result',
    (envelope) => (envelope.event === 'roster_imported' ? { value: envelope.payload } : undefined))
}

const FOLDER_KEY = 'doggies.roster.folder'

/** 前回選んだ名簿のフォルダ（画面の利便。core は場所を覚えない）。読めなければ無いものとして扱う。 */
export function rememberedRosterDir(): string | null {
  try {
    return window.localStorage.getItem(FOLDER_KEY)
  } catch {
    return null
  }
}

export function rememberRosterDir(rosterDir: string): void {
  try {
    window.localStorage.setItem(FOLDER_KEY, rosterDir)
  } catch {
    // 覚えられなくても取り込みは続けられる（次に開いたとき選び直すだけ）
  }
}

/**
 * CLI が結果を返さずに終わった失敗を applog に残す。結果を返した失敗は CLI が案件の RunLog に残す。
 * 人の名前は残さない（案件・名簿のフォルダ・理由だけ）。診断のための配管なので、書けなくても画面は止めない。
 */
export function recordRosterImportFailure(projectDir: string, rosterDir: string, reason: string): void {
  void appendAppLog(`[roster] import failed: project=${projectDir} roster_dir=${rosterDir} reason=${reason}`).catch(() => {})
}
