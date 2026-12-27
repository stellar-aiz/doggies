import { spawnOneShotEvent } from "./doggies-oneshot"
// doggies のプロジェクトレジストリ（#1214/#1215）の起動ラッパー。
//
// かつては `list-projects -- <org_root>` で org_root 配下を都度列挙していたが、#1214 で
// ~/.doggies/config/projects.json レジストリを正典にした。desktop はこのレジストリを
// `project` グループ（list / import / remove / create / relink / favorite）で操作する
// （org_root 概念は UI から消える・#1215。登録動詞は import に一本化・#1317）。
//
// 「1 イベントで resolve する Promise アダプタ」パターン。書き込み系は
// 保存後の**レジストリ全件**を projects_listed で返すため、呼び出し側は再 fetch せず戻り値で
// 一覧を更新できる。CLI 側のバリデーション失敗は error イベントで届くので message を投げる。

import {
  spawnDoggies,
  type DoggiesEnvelope,
  type RestructurePlan,
  type RestructureReport,
} from './doggies'
import { spawnLlmDoggies } from './llm-backend'

// org_id は registry（~/.doggies/config/projects.json）で明示設定された project のみ持つ
// （既定は未設定・#1216）。設定継承先と、作成・インポート時に選べる所属（org）の識別子。
// 未設定の project は「既定の所属」に属する（#3147）。
// org_name は CLI が出力時に添える、利用者が付けた所属の表示名（#3148）。付けていなければ null で、
// #3148 より前の CLI では欠ける。無いときに出す文言（id・「既定の所属」）は desktop が画面の言語で決める。
// missing はレジストリの path がディスクに存在しない（フォルダのリネーム / 移動で stale に
// なった）ことを示す実行時フラグ（#1315）。CLI が list / 書き込み系の応答で毎回計算して
// 付与するもので、projects.json には保存されない。
export type ProjectEntry = {
  name: string
  path: string
  org_id?: string
  org_name?: string | null
  favorite?: boolean
  missing?: boolean
}

/** `projects_listed` で resolve しつつ、その前に流れる途中イベントを collect へ渡す（#1932）。
 *
 * `project` グループは元来「1 コマンド = 1 envelope」だが、`--restructure` は整理案 /
 * 適用結果を `projects_listed` の**前**に別イベントで流す（#1906）。collect を渡さない
 * 呼び出し（従来の全関数）は未知イベントを読み飛ばす挙動のままで、契約は変わらない。 */
function runProjects(
  repoRoot: string,
  args: string[],
  collect?: (envelope: DoggiesEnvelope) => void,
  llmProjectDir?: string
): Promise<ProjectEntry[]> {
  // Promise は一度 settle すると以降の resolve/reject を無視する（ECMAScript 仕様）ため、
  // projects_listed で resolve 済みの後に onClose/onError/catch が reject を呼んでも無害。
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    const spawn = llmProjectDir
      ? (options: Parameters<typeof spawnDoggies>[0]) => spawnLlmDoggies({ ...options, projectDir: llmProjectDir })
      : spawnDoggies
    spawn({
      repoRoot,
      args,
      secretCapabilities: [],
      onEvent: (envelope) => {
        if (envelope.event === 'projects_listed') resolve(envelope.payload.projects)
        else if (envelope.event === 'error') fail(new Error(envelope.payload.message))
        else collect?.(envelope)
      },
      onClose: () => reject(new Error(`doggies ${args.slice(0, 2).join(' ')} closed without emitting a result`)),
      onError: fail,
    }).catch(fail)
  })
}

/** 選択済み案件での起動を 1 件だけ記録する。画面の切り替えは待たせない。 */
export async function recordProjectOpen(repoRoot: string, path: string): Promise<void> {
  await spawnDoggies({
    repoRoot,
    args: ['project', 'opened', '--', path],
    secretCapabilities: [],
    onEvent: () => {},
  })
}

/** レジストリ登録済みプロジェクトの一覧（#1214 AC-4）。 */
export function listProjects(repoRoot: string): Promise<ProjectEntry[]> {
  return runProjects(repoRoot, ['project', 'list', '--json'])
}

// プロジェクト種別（project.type）。正本は {project}/.doggies/settings.json で、
// レジストリ登録と同時に `--project-type` で書ける。省略時は CLI 側も書かない
// （インポートで設定済みの type を黙って上書きしないため）。
// リテラルは CLI 側 enum（models/settings.py の ProjectType）と 1:1 対応。desktop 内の
// 単一ソースはこの配列で、型はここから導出する（getProjectType の判定も同じ配列を使う）。
export const PROJECT_TYPES = ['strategy', 'software_dev', 'due_diligence', 'cost_reduction'] as const
export type ProjectType = (typeof PROJECT_TYPES)[number]

/** 既存プロジェクトフォルダを登録する（インポート）。ユーザー選択パスは `--` の後ろに置く。
 * 登録動詞は CLI 側で `project import` に一本化された（旧 `project add`・#1317）。
 *
 * `--ensure` は常に渡す（#1905）。desktop の「既存フォルダをインポート」は「不足している標準
 * フォルダを補完して取り込む」意味論であり、doggies と無関係に作られたフォルダ（marker 無し）
 * も 1 操作で取り込めなければならない。既存ファイルには触れない（CLI 側は `exist_ok` の
 * mkdir のみ）。CLI 既定を変えていないので、素の `project import` の誤登録ガード（#1214 AC-3）
 * は CLI 利用者に対して従来どおり効く。 */
export function importProject(
  repoRoot: string,
  path: string,
  orgId?: string,
  projectType?: ProjectType
): Promise<ProjectEntry[]> {
  const orgArgs = orgId ? ['--org-id', orgId] : []
  const typeArgs = projectType ? ['--project-type', projectType] : []
  return runProjects(repoRoot, ['project', 'import', '--json', '--ensure', ...orgArgs, ...typeArgs, '--', path])
}

// --- インポートの整理（--restructure・#1906/#1932）---------------------------
//
// 「既存フォルダをインポート」の意味論は「標準フォルダを ensure し、既存のコンテンツが
// あれば整理をして、初期設定をする」（#1863）。整理は**無言では動かさない**ため二段に分ける:
//
//   1. プラン相 … `--restructure`（LLM 1 turn）。何も動かさず整理案だけを出す
//   2. 適用相 … `--restructure --only <source> …`（LLM 0 turn）。承認された項目だけを動かす
//
// `--only` のキーは `restructure_planned` の `source` をそのまま返せばよい（CLI 側が
// NFC で照合する）。プランは CLI が `.doggies/restructure/plan.json` に永続化しており、
// 適用相は LLM を再実行せずそれを読むので「承認したプラン」と「適用されたプラン」がずれない。

// 形（items / unclassified / moved / skipped）は envelope の payload そのものなので、
// 定義は doggies.ts の 1 箇所に置き、呼び出し側の窓口としてここから再輸出する。
export type {
  RestructureItem,
  RestructurePlan,
  RestructureReport,
  RestructureUnclassified,
} from './doggies'

/** インポートと同時に整理案を作らせる（プラン相。LLM 1 turn・ファイルは動かない）。
 *
 * レジストリ登録は整理相の**前**に済むため、プラン生成が失敗して reject した場合でも
 * プロジェクトは登録済みである（呼び出し側は一覧を読み直すこと）。 */
export async function planRestructure(
  repoRoot: string,
  path: string,
  orgId?: string,
  projectType?: ProjectType
): Promise<{ projects: ProjectEntry[]; plan: RestructurePlan | null }> {
  const orgArgs = orgId ? ['--org-id', orgId] : []
  const typeArgs = projectType ? ['--project-type', projectType] : []
  let plan: RestructurePlan | null = null
  const projects = await runProjects(
    repoRoot,
    ['project', 'import', '--json', '--ensure', '--restructure', ...orgArgs, ...typeArgs, '--', path],
    (envelope) => {
      if (envelope.event === 'restructure_planned') plan = envelope.payload
    },
    path
  )
  return { projects, plan }
}

/** 承認された項目だけを適用する（適用相。LLM 0 turn）。
 *
 * `--project-type` は再送しない（プラン相で設定済みの種別を二度書きに行かない）。
 * 全件適用のショートカットは CLI 側に無く、承認済みの source を列挙する形に揃える。 */
export async function applyRestructure(
  repoRoot: string,
  path: string,
  sources: string[]
): Promise<{ projects: ProjectEntry[]; report: RestructureReport | null }> {
  const onlyArgs = sources.flatMap((source) => ['--only', source])
  let report: RestructureReport | null = null
  const projects = await runProjects(
    repoRoot,
    ['project', 'import', '--json', '--ensure', '--restructure', ...onlyArgs, '--', path],
    (envelope) => {
      if (envelope.event === 'restructure_applied') report = envelope.payload
    }
  )
  return { projects, report }
}

/** プロジェクトを管理対象から外す（フォルダ自体は削除しない）。 */
export function removeProject(repoRoot: string, path: string): Promise<ProjectEntry[]> {
  return runProjects(repoRoot, ['project', 'remove', '--json', '--', path])
}

/** path に標準フォルダ構造の新規プロジェクトフォルダを作成し、登録する。登録名は CLI 側の
 * 既定（path のフォルダ名）に委ねる。desktop はユーザーに新規フォルダ名を必ず指定させるので、
 * 登録名だけを別に持たせる `--name` override は UI から撤去した（#1740）。 */
export function createProject(
  repoRoot: string,
  path: string,
  orgId?: string,
  projectType?: ProjectType
): Promise<ProjectEntry[]> {
  const orgArgs = orgId ? ['--org-id', orgId] : []
  const typeArgs = projectType ? ['--project-type', projectType] : []
  return runProjects(repoRoot, ['project', 'create', '--json', ...orgArgs, ...typeArgs, '--', path])
}

/** 登録済みプロジェクトのお気に入りを設定する（#1239）。保存後の全件を返す。 */
export function setFavorite(repoRoot: string, path: string, favorite: boolean): Promise<ProjectEntry[]> {
  return runProjects(repoRoot, ['project', 'favorite', '--json', favorite ? '--on' : '--off', '--', path])
}

/** リネーム / 移動で stale になったプロジェクトの登録を newPath へ付け替える（#1315）。
 * favorite / org_id は CLI 側で引き継がれる。保存後の全件を返す。 */
export function relinkProject(repoRoot: string, oldPath: string, newPath: string): Promise<ProjectEntry[]> {
  return runProjects(repoRoot, ['project', 'relink', '--json', '--', oldPath, newPath])
}

export function getProjectLogDir(repoRoot: string, projectDir: string): Promise<string> {
  return spawnOneShotEvent(repoRoot, ["project", "log-dir", "--", projectDir],
    { ok: "project_log_dir", refused: "error" }, payload => String(payload.path))
}
