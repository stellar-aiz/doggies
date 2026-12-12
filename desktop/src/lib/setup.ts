// doggies shepherd setup（#948）の起動 + 進捗状態機械（#952）。
//
// spawnDoggies は husky/shepherd を問わず任意の doggies サブコマンドの JSONL を
// relay する dumb relay（#945/#949）なので、ここでは args を固定した薄いラッパーと、
// 受け取った DoggiesEnvelope から進捗状態を組み立てる純粋な reducer だけを持つ。

import { spawnDoggies, type DoggiesEnvelope, type SpawnDoggiesOptions } from './doggies'
import { announcePluginsChanged } from './plugins'

export interface RunSetupOptions extends Pick<SpawnDoggiesOptions, 'repoRoot' | 'onClose' | 'onError'> {
  onEvent: (envelope: DoggiesEnvelope) => void
}

/**
 * セットアップは犬ごとに独立した CLI・独立したプロセスで走る（#1573）。husky の取得物（Node・deck-tools・
 * 公式 plugin）は #2946 で無くなったので、今は shepherd だけ。
 */
export type SetupRunKey = 'shepherd'

export function runShepherdSetup(options: RunSetupOptions) {
  return spawnDoggies({ ...options, args: ['shepherd', 'setup', '--json'], secretCapabilities: [] })
}

/**
 * 音声認識モデルを、ダウンロードせずに利用者が選んだフォルダ（依存パック）から入れる（#55）。
 * 照合・配置・RunLog は Core（`doggies deps ensure --pack`）が行い、JSONL は `shepherd setup` と同じ語彙で返る。
 * パックの plugins/ から plugin も入りうるので、終わったら成否にかかわらず plugin の入れ替えを知らせる（#74。
 * ほかのアセットが失敗しても plugin は入っていることがある）。設定画面と初回セットアップのどちらから走らせても同じ。
 */
export function runSetupFromPack(pack: string, options: RunSetupOptions) {
  return spawnDoggies({
    ...options,
    args: ['deps', 'ensure', '--pack', pack, '--json'],
    secretCapabilities: [],
    onClose: (exit) => {
      options.onClose?.(exit)
      void announcePluginsChanged()
    },
  })
}

/** 依存パックから入れる plugin のアセット名（`plugin:<name>@<version>`、版が読めなければ `plugin:<name>`。#59）。 */
export type PackPlugin = { name: string; version: string | null }

export function parsePluginAsset(asset: string): PackPlugin | null {
  if (!asset.startsWith('plugin:')) return null
  const rest = asset.slice('plugin:'.length)
  const at = rest.indexOf('@')
  return at < 0 ? { name: rest, version: null } : { name: rest.slice(0, at), version: rest.slice(at + 1) || null }
}

/** アセットの表示名。plugin は `name version`、それ以外は Core の名前のまま。 */
export function assetLabel(asset: string): string {
  const plugin = parsePluginAsset(asset)
  if (plugin === null) return asset
  return plugin.version ? `${plugin.name} ${plugin.version}` : plugin.name
}

/**
 * 依存パックの plugin のアセットか（#59）。`plugin:<name>…` と、`plugins/` を読めなかったことを表す `plugins`
 * （Core の `commands/deps/pack.py` の `_unreadable_plugins_asset`）。
 */
export function isPackPluginAsset(asset: string): boolean {
  return asset.startsWith('plugin:') || asset === 'plugins'
}

/** 文字起こしのモデルのアセットか（`{形式}:{キー}`。Core の `shepherd/setup.STT_MODEL_ASSET_PREFIXES`）。 */
export function isModelAsset(asset: string): boolean {
  return asset.startsWith('ggml:') || asset.startsWith('gguf:')
}

/**
 * Shepherd が会議を始められるかを決める phase（#59）。依存パックの plugin の失敗は数えない。
 *
 * 依存パックは同じ run でモデルと plugin を入れるので、plugin が 1 つ断られただけで run は failed になる。
 * それで会議を始められなくすると、モデルが揃っているのに再起動まで何もできない。plugin の失敗は
 * 進捗表示（`SetupProgressIndicator` の failed の行と診断情報）と RunLog に残り、ここでだけ外す。
 * run 自体の失敗（spawn・プロセスのエラー）と、plugin 以外のアセット（モデル・chromium）の失敗は従来どおり failed。
 */
export function shepherdSetupPhase(state: SetupState): SetupPhase {
  if (state.phase !== 'failed' || state.diagnostics?.error) return state.phase
  const failed = Object.entries(state.assets).filter(([, { status }]) => status === 'failed').map(([asset]) => asset)
  return failed.length > 0 && failed.every(isPackPluginAsset) ? 'completed' : 'failed'
}

/** 入れ終えた（completed の）plugin。表示順は Core の到着順。 */
export function installedPlugins(assets: Record<string, AssetState>): PackPlugin[] {
  return Object.entries(assets).flatMap(([asset, { status }]) => {
    const plugin = status === 'completed' ? parsePluginAsset(asset) : null
    return plugin ? [plugin] : []
  })
}

export type AssetStatus = 'queued' | 'downloading' | 'completed' | 'failed'
export type SetupPhase = 'idle' | 'running' | 'completed' | 'failed'
export type SetupErrorSource = 'spawn' | 'process'

// error は failed のときだけ意味を持つ（#999 フォローアップ: 失敗理由をUIで見せるため
// asset_download_failed の payload.error を握りつぶさず保持する）。
export type AssetState = { status: AssetStatus; error?: string }

export type SetupDiagnosticError = {
  source: SetupErrorSource
  name?: string
  message: string
}

export type SetupDiagnostics = {
  error?: SetupDiagnosticError
  exit?: { code: number | null; signal: number | null }
}

export type SetupState = {
  phase: SetupPhase
  assets: Record<string, AssetState>
  diagnostics?: SetupDiagnostics
}

export const initialSetupState: SetupState = { phase: 'idle', assets: {} }

function readStringProperty(value: object, key: 'name' | 'message'): string | undefined {
  try {
    const property = Reflect.get(value, key)
    return typeof property === 'string' && property.length > 0 ? property : undefined
  } catch {
    return undefined
  }
}

/**
 * shell/spawn が渡す unknown error を共有可能な allowlist 形へ落とす。
 * raw object の列挙・JSON 化はせず、string または name/message だけを読む。
 */
export function normalizeSetupError(source: SetupErrorSource, error: unknown): SetupDiagnosticError {
  if (typeof error === 'string') {
    return { source, message: error || 'Unknown setup error' }
  }
  if (typeof error === 'object' && error !== null) {
    const name = readStringProperty(error, 'name')
    const message = readStringProperty(error, 'message') ?? 'Unknown setup error'
    return { source, ...(name ? { name } : {}), message }
  }
  return { source, message: 'Unknown setup error' }
}

/** 既存の失敗判定を維持したまま、UI へ渡す run 単位の原因を保持する。 */
export function applySetupFailure(state: SetupState, source: SetupErrorSource, error: unknown): SetupState {
  return {
    ...state,
    phase: 'failed',
    diagnostics: { ...state.diagnostics, error: normalizeSetupError(source, error) },
  }
}

/** process close は観測情報だけを追加し、phase 判定には使わない。 */
export function applySetupExit(
  state: SetupState,
  exit: { code: number | null; signal: number | null },
): SetupState {
  return { ...state, diagnostics: { ...state.diagnostics, exit: { code: exit.code, signal: exit.signal } } }
}

/** 犬ごとの state から、ユーザーが共有できる診断本文を決定的に生成する。 */
export function serializeSetupDiagnostics(states: Record<SetupRunKey, SetupState>): string {
  const lines = ['doggies AI setup diagnostics']
  for (const key of ['shepherd'] as const satisfies readonly SetupRunKey[]) {
    const state = states[key]
    lines.push('', `[${key}]`, `phase: ${state.phase}`)
    if (state.diagnostics?.error) {
      const { source, name, message } = state.diagnostics.error
      lines.push(`error.source: ${source}`)
      if (name) lines.push(`error.name: ${name}`)
      lines.push(`error.message: ${message}`)
    }
    if (state.diagnostics?.exit) {
      lines.push(`exit.code: ${state.diagnostics.exit.code ?? 'null'}`)
      lines.push(`exit.signal: ${state.diagnostics.exit.signal ?? 'null'}`)
    }
    lines.push('assets:')
    const assets = Object.entries(state.assets)
    if (assets.length === 0) {
      lines.push('- (none)')
      continue
    }
    for (const [asset, assetState] of assets) {
      lines.push(`- ${asset}: ${assetState.status}`)
      if (assetState.error) lines.push(`  error: ${assetState.error}`)
    }
  }
  return lines.join('\n')
}

// asset_queued/started/completed の payload 形状 { asset: string } は共通なので、
// event → status のマップ 1 個で 3 ケースをまとめる（微妙に違うコピペを避ける）。
// asset_download_failed は payload に error も含むため下の専用分岐で扱う。
const ASSET_EVENT_STATUS: Partial<Record<DoggiesEnvelope['event'], AssetStatus>> = {
  asset_queued: 'queued',
  asset_download_started: 'downloading',
  asset_download_completed: 'completed',
}

/**
 * DoggiesEnvelope を SetupState に畳み込む純粋関数。setup 語彙に該当しない
 * イベント（husky の chat_started 等）は無視して state をそのまま返す
 * （このモジュールの spawnDoggies 呼び出しは常に `shepherd setup` 専用のため
 * 実際には混在しないが、DoggiesEnvelope が共有 union である以上 exhaustive には
 * 扱わない）。
 */
export function applySetupEvent(state: SetupState, envelope: DoggiesEnvelope): SetupState {
  if (envelope.event === 'asset_download_failed') {
    const { asset, error } = envelope.payload
    return { ...state, assets: { ...state.assets, [asset]: { status: 'failed', error } } }
  }
  const assetStatus = ASSET_EVENT_STATUS[envelope.event]
  if (assetStatus && 'asset' in envelope.payload) {
    return { ...state, assets: { ...state.assets, [envelope.payload.asset]: { status: assetStatus } } }
  }
  switch (envelope.event) {
    case 'stream_started':
      return state.phase === 'idle' ? { ...state, phase: 'running' } : state
    case 'setup_completed': {
      // 既完了アセットは asset_queued のみで download_started/completed を経ないため
      // （#948: is_ready() な asset は queued のまま downloading に遷移しない）、
      // 最終イベントで succeeded/failed を正として assets を上書きし、
      // 個別イベントを経なかったアセットの表示状態も終端に揃える。failed は
      // asset_download_failed で既に error を保持済みのはずなので温存する
      // （succeeded/failed 配列自体には理由が含まれないため）。
      const assets = { ...state.assets }
      for (const asset of envelope.payload.succeeded) assets[asset] = { status: 'completed' }
      for (const asset of envelope.payload.failed) {
        assets[asset] = { status: 'failed', error: assets[asset]?.error }
      }
      return { ...state, assets, phase: envelope.payload.failed.length > 0 ? 'failed' : 'completed' }
    }
    default:
      return state
  }
}

/**
 * 犬ごとのセットアップ実行を **1 つの進捗表示へ** 畳む純粋関数（#1573。#2946 以降の実行は shepherd だけ）。
 *
 * 各実行は独立プロセスで、それぞれが自分の `setup_completed` を出す。実行ごとの
 * SetupState を分けずに 1 つへ流し込むと、先に終わった側の `setup_completed` で
 * phase が completed になり、まだ走っている側の進捗が画面から消える。
 *
 * **畳んだ値を能力ゲートに使ってはならない。** 犬 A のアセットが失敗したことを理由に
 * 犬 B の起動を止めてしまう（#2946 より前の実例: Node.js が無い Mac で husky の pptxgenjs の
 * 取得が失敗すると、shepherd の listen が永久に開始不可になった）。ゲートはその犬自身の状態
 * （`states.shepherd` 等）を見る。だから provider は実行ごとの状態を配り、
 * 畳むのは進捗表示だけにする。
 *
 * phase は「1 つでも失敗なら failed」「全部 completed なら completed」の順で決める
 * （失敗を成功で塗り潰さない）。assets はアセット名が実行をまたいで衝突しないので
 * そのまま合流させる。
 */
export function combineSetupStates(states: SetupState[]): SetupState {
  const assets = Object.assign({}, ...states.map((s) => s.assets)) as SetupState['assets']
  const phases = states.map((s) => s.phase)
  if (phases.includes('failed')) return { phase: 'failed', assets }
  if (phases.length > 0 && phases.every((p) => p === 'completed')) return { phase: 'completed', assets }
  if (phases.includes('running')) return { phase: 'running', assets }
  return { phase: 'idle', assets }
}
