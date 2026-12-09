// v2 plugin の husky おすすめ操作（`suggestions.husky`。#3274 で family ごと）と、人が host 道具を動かす入口（`actions`。#2716）を
// manifest 一覧から取得する。
import { emit, listen } from '@tauri-apps/api/event'
import { appendAppLog } from './app-log'
import { spawnOneShot } from './doggies-oneshot'
import { isRecord, str } from './json-guards'
import { validLauncherFiles, type LauncherFiles } from './launcher-files'

// manifest 一覧の読み取りだけを実行し、plugin の Python は動かさない。
// 状態は hooks/plugin-suggestions-provider.tsx が保持する。

/** plugin のおすすめ操作のカード 1 枚（#2374）。 */
export type PluginCard = {
  title: string
  hint: string
  /** `/<plugin>:<leaf>`。husky の chat turn にそのまま送る文字列（core が組み立てる）。 */
  prompt: string
  launcher?: { type?: 'basic' | 'files'; question?: string; placeholder?: string; files?: LauncherFiles }
}

/** family 1 つ（#3274）。desktop の折りたたみグループ 1 つになる。 */
export type PluginFamily = {
  /** グループの鍵（plugin の中で一意な family の名前）。 */
  name: string
  /** グループの見出し（family の題。無ければ名前）。 */
  title: string
  cards: PluginCard[]
}

/**
 * husky のおすすめ操作に足す plugin 1 つ分（`plugin list --json` の `suggestions.husky`）。
 * core が plugin の宣言の family からカードを組み、desktop は受け取った入れ子のまま並べる。
 */
export type PluginSuggestionGroup = { plugin: string; families: PluginFamily[] }

function parseCard(item: unknown): PluginCard | null {
  if (!isRecord(item)) return null
  const title = str(item.title)
  const prompt = str(item.prompt)
  if (!title || !prompt) return null
  if (isRecord(item.launcher) && item.launcher.type !== undefined && item.launcher.type !== 'basic' && item.launcher.type !== 'files') return null
  if (isRecord(item.launcher) && item.launcher.type === 'files' && !validLauncherFiles(item.launcher.files)) return null
  const launcher: PluginCard['launcher'] = isRecord(item.launcher) ? {
    ...(item.launcher.type === 'basic' || item.launcher.type === 'files' ? { type: item.launcher.type as 'basic' | 'files' } : {}),
    ...(item.launcher.type === 'files' && validLauncherFiles(item.launcher.files) ? { files: item.launcher.files } : {}),
    ...(typeof item.launcher.question === 'string' && item.launcher.question.trim() ? { question: item.launcher.question } : {}),
    ...(typeof item.launcher.placeholder === 'string' && item.launcher.placeholder.trim() ? { placeholder: item.launcher.placeholder } : {}),
  } : undefined
  return { title, hint: typeof item.hint === 'string' ? item.hint : '', prompt,
    ...(launcher && Object.keys(launcher).length > 0 ? { launcher } : {}) }
}

/**
 * `plugins_listed` の payload.plugins から、読み込める（status === "installed"）plugin の
 * `suggestions.husky` を取り出す。plugin は一覧の順、family とカードは core が並べた順。型の崩れたカード（title /
 * prompt が空・文字列でない）と名前の無い family は捨て、カードが残らない family・plugin は出さない。hint は補足
 * なので欠けても空文字で残し、family の題が無ければ名前を使う。
 */
export function parsePluginSuggestions(plugins: unknown): PluginSuggestionGroup[] {
  if (!Array.isArray(plugins)) return []
  const out: PluginSuggestionGroup[] = []
  for (const plugin of plugins) {
    if (!isRecord(plugin) || plugin.status !== 'installed') continue
    const name = str(plugin.name)
    if (!name || !isRecord(plugin.suggestions) || !Array.isArray(plugin.suggestions.husky)) continue
    const families: PluginFamily[] = []
    for (const family of plugin.suggestions.husky) {
      if (!isRecord(family) || !Array.isArray(family.cards)) continue
      const familyName = str(family.name)
      if (!familyName) continue
      const cards = family.cards.map(parseCard).filter((c): c is PluginCard => c !== null)
      if (cards.length > 0) families.push({ name: familyName, title: str(family.title) || familyName, cards })
    }
    if (families.length > 0) out.push({ plugin: name, families })
  }
  return out
}

/**
 * プロジェクト設定に出す、人が host 道具を動かす入口（#2716。plugin の宣言の `actions.project_settings`）。
 * desktop は宣言どおりにフォームを組むだけで、plugin 名・道具名・引数の意味を知らない。
 */
export type PluginAction = {
  plugin: string
  title: string
  hint: string
  /** 動かす道具の名前（`doggies tool <plugin>:<run> --yes <入力>`）。 */
  run: string
  /** 利用者が打つ文字列 1 つ（道具の引数になる）。 */
  input: { label: string; placeholder: string }
  /** 入力を引数の先頭にして事前に許可する道具の提案（ダイアログで承認してから書く）。無ければ null。 */
  grant: string[] | null
}

/**
 * `plugins_listed` の payload.plugins から、installed な plugin の `actions.project_settings` を取り出す（plugin は
 * 一覧の順、項目は宣言順）。崩れた項目は捨て、grant は prefix が input.name を指すときだけ採る（core が検査済みだが、
 * desktop は読んだ値を信用しない）。
 */
export function parsePluginActions(plugins: unknown): PluginAction[] {
  if (!Array.isArray(plugins)) return []
  const out: PluginAction[] = []
  for (const plugin of plugins) {
    if (!isRecord(plugin) || plugin.status !== 'installed') continue
    const name = str(plugin.name)
    if (!name || !isRecord(plugin.actions) || !Array.isArray(plugin.actions.project_settings)) continue
    for (const item of plugin.actions.project_settings) {
      if (!isRecord(item) || !isRecord(item.input)) continue
      const title = str(item.title)
      const run = str(item.run)
      const inputName = str(item.input.name)
      const label = str(item.input.label)
      if (!title || !run || !inputName || !label) continue
      let grant: string[] | null = null
      if (isRecord(item.grant) && Array.isArray(item.grant.tools) && item.grant.prefix === inputName) {
        const tools = item.grant.tools.filter((t): t is string => typeof t === 'string' && t.length > 0)
        if (tools.length > 0) grant = tools
      }
      out.push({
        plugin: name,
        title,
        hint: typeof item.hint === 'string' ? item.hint : '',
        run,
        input: { label, placeholder: typeof item.input.placeholder === 'string' ? item.input.placeholder : '' },
        grant,
      })
    }
  }
  return out
}

/**
 * `plugin list --json` を 1 回 spawn し、`plugins_listed` の payload.plugins（生の一覧）を返す。覚えない（一覧を持つのは
 * hooks/plugin-suggestions-provider.tsx だけ。#74）。結果を出さずに閉じたら reject する。
 */
export function listPlugins(repoRoot: string): Promise<unknown[]> {
  return spawnOneShot(
    repoRoot,
    ['plugin', 'list', '--json'],
    'doggies plugin list closed without emitting a result',
    (envelope) => (envelope.event === 'plugins_listed' ? { value: envelope.payload.plugins } : undefined),
  )
}

// `plugin list --json` は 1 回だけ spawn して suggestions と actions で共用する。plugin が入れ替わったら
// （#74。依存パックからの取り込み）捨てて、次の呼び出しで読み直す。捨てる前に走り出した spawn が失敗しても、
// 捨てた後のキャッシュは消さない（失敗時に消すのは自分が入れた promise のときだけ）。
let cachedPlugins: Promise<unknown[]> | null = null

function getListedPlugins(repoRoot: string): Promise<unknown[]> {
  if (!cachedPlugins) {
    const promise: Promise<unknown[]> = listPlugins(repoRoot).catch((e: unknown) => {
      if (cachedPlugins === promise) cachedPlugins = null
      throw e
    })
    cachedPlugins = promise
  }
  return cachedPlugins
}

function dropListedPlugins(): void {
  cachedPlugins = null
}

/** plugin が入れ替わった合図（#74）。送り手も受け手もこのファイルの 2 つの関数だけを使い、名前を知らない。 */
const PLUGINS_CHANGED = 'plugins-changed'

/**
 * plugin を入れ替えた側が呼ぶ（#74）。このウィンドウの一覧を捨て、全ウィンドウ（自分を含む）に知らせる。
 * 送れなくても失敗を applog に残すだけで投げない（このウィンドウの次の読み出しは新しい一覧になる）。
 */
export async function announcePluginsChanged(): Promise<void> {
  dropListedPlugins()
  try {
    await emit(PLUGINS_CHANGED)
    void appendAppLog('[plugins] announced plugins changed').catch(() => {})
  } catch (error) {
    void appendAppLog(`[plugins] announce plugins changed failed detail=${error instanceof Error ? error.message : String(error)}`).catch(() => {})
  }
}

/**
 * plugin の入れ替えを受けたら、一覧を捨ててから `onChanged` を呼ぶ（#74）。登録をやめる関数を返す。
 * 一覧を捨てるのはここなので、受けたウィンドウの `getPluginSuggestions` / `getPluginActions` は次から読み直す。
 */
export function onPluginsChanged(onChanged: () => void): Promise<() => void> {
  return listen(PLUGINS_CHANGED, () => {
    dropListedPlugins()
    onChanged()
  })
}

/** 読み込める plugin の husky おすすめ操作を取得する（メモ化。失敗時は再試行可能）。 */
export async function getPluginSuggestions(repoRoot: string): Promise<PluginSuggestionGroup[]> {
  return parsePluginSuggestions(await getListedPlugins(repoRoot))
}

/** 読み込める plugin の、プロジェクト設定に出す入口を取得する（suggestions と同じ 1 回の spawn を共用）。 */
export async function getPluginActions(repoRoot: string): Promise<PluginAction[]> {
  return parsePluginActions(await getListedPlugins(repoRoot))
}

/** テスト専用: メモ化キャッシュをリセットする。 */
export const __testing = { resetPluginSuggestionsCache: () => { cachedPlugins = null } }
