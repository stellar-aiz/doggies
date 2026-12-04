// プロジェクト設定（{project}/.doggies/settings.json 等）の読み書きラッパー。
//
// `doggies project settings get/set <dir> <key> [<value>] --json` の
// settings_value / settings_saved（いずれも 1 イベントの静的結果）を Promise に写す。
// projects.ts と同じ「1 イベントで resolve する Promise アダプタ」パターン。
// project 層フィールドの GUI 編集（ProjectSettingsDialog・#1343）が set を、
// use-project-type / 同ダイアログのハイドレートが get を使う。

import { spawnOneShot } from './doggies-oneshot'
import { PROJECT_TYPES, type ProjectType } from './projects'

/**
 * `project settings get <dir> <key> --json` の実効値（`--layer` 省略 = 3 層マージ後）を返す。
 * 未設定は null。ProjectSettingsDialog のハイドレートで各 project 層 key に使う。
 */
export function getProjectSetting(repoRoot: string, projectDir: string, key: string): Promise<string | null> {
  return spawnOneShot(
    repoRoot,
    ['project', 'settings', 'get', '--json', '--', projectDir, key],
    'doggies project settings get closed without emitting a result',
    (envelope) => (envelope.event === 'settings_value' ? { value: envelope.payload.value } : undefined),
  )
}

/**
 * `project settings set <dir> <key> <value> --json` で 1 key を書き込む（#1343）。
 * `--layer` は省略し、key の default_layer へ CLI 側で自動ルーティングさせる（#1318）。
 * connector の設定は宣言した層へ CLI が書く（#2495）。settings_saved で resolve・error で reject する。
 */
export function setProjectSetting(repoRoot: string, projectDir: string, key: string, value: string): Promise<void> {
  return spawnOneShot(
    repoRoot,
    ['project', 'settings', 'set', '--json', '--', projectDir, key, value],
    'doggies project settings set closed without emitting a result',
    (envelope) => (envelope.event === 'settings_saved' ? { value: undefined } : undefined),
  )
}

/** secret を argv に載せずに書く（`--value-stdin`。#2611）。改行を含む値は渡せない。 */
export function setProjectSettingFromStdin(repoRoot: string, projectDir: string, key: string, value: string): Promise<void> {
  if (/[\r\n]/.test(value)) return Promise.reject(new Error('value must be a single line'))
  return spawnOneShot(
    repoRoot,
    ['project', 'settings', 'set', '--value-stdin', '--json', '--', projectDir, key],
    'doggies project settings set closed without emitting a result',
    (envelope) => (envelope.event === 'settings_saved' ? { value: undefined } : undefined),
    { stdinLine: value },
  )
}

export type ProjectSettingsListing = {
  /** dotted key → 表示値（secret は伏せ字、未設定は null）。 */
  settings: Record<string, string | null>
  /** 旧キーから読んだ項目の由来（`legacy:<key>@<層>`）。 */
  legacySources: Record<string, string>
  /** 旧設定を引き継ぐ connector が入っていないときの、本体が返す導入コマンド。 */
  installHints: string[]
}

/** `project settings list --json`（`--layer` 省略 = 通知と同じ規則で読んだ値）。 */
export function listProjectSettings(repoRoot: string, projectDir: string): Promise<ProjectSettingsListing> {
  return spawnOneShot(
    repoRoot,
    ['project', 'settings', 'list', '--json', '--', projectDir],
    'doggies project settings list closed without emitting a result',
    (envelope) =>
      envelope.event === 'settings_listed'
        ? {
            value: {
              settings: envelope.payload.settings,
              legacySources: envelope.payload.legacy_sources ?? {},
              installHints: (envelope.payload.missing_connectors ?? []).map((m) => m.install),
            },
          }
        : undefined,
  )
}

/**
 * プロジェクトの実効種別（walk-up マージ後の project.type）を返す。
 * 未設定・未知値は null（呼び出し側が既定へフォールバックする）。
 */
export async function getProjectType(repoRoot: string, projectDir: string): Promise<ProjectType | null> {
  const value = await getProjectSetting(repoRoot, projectDir, 'project.type')
  return value !== null && (PROJECT_TYPES as readonly string[]).includes(value) ? (value as ProjectType) : null
}
