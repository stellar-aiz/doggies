// 導入済みの通知先（connector）と、その設定の宣言を読む（#2611）。
//
// `doggies connector list --json` の `connectors_listed` を読むだけで、connector のコードは動かさない。
// 入力欄は宣言（declared_settings）だけから作り、desktop は通知先のサービス名を持たない（憲章 2）。
import { spawnOneShot } from './doggies-oneshot'

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

/** connector.json の `settings.<name>` の 1 件。`key` は `project settings set` に渡す dotted key。 */
export type ConnectorSettingSpec = {
  key: string
  name: string
  type: 'string' | 'boolean'
  layer: 'org' | 'project'
  required: boolean
  secret: boolean
  description: string
}

export type ConnectorInfo = {
  name: string
  /** installed 以外は導入に失敗している（detailCode が理由）。宣言は空。 */
  installed: boolean
  detailCode: string | null
  /** 宣言した能力（connector.json の `provides`）。desktop はサービス名ではなく、これで使える操作を決める（#164）。 */
  provides: string[]
  settings: ConnectorSettingSpec[]
}

function parseSpec(raw: unknown): ConnectorSettingSpec | null {
  if (!isRecord(raw) || typeof raw.key !== 'string' || typeof raw.name !== 'string') return null
  if (raw.type !== 'string' && raw.type !== 'boolean') return null
  if (raw.layer !== 'org' && raw.layer !== 'project') return null
  return {
    key: raw.key,
    name: raw.name,
    type: raw.type,
    layer: raw.layer,
    required: raw.required === true,
    secret: raw.secret === true,
    description: typeof raw.description === 'string' ? raw.description : '',
  }
}

/** `connectors_listed` の payload.connectors を解釈する。名前の無い要素と型の崩れた宣言は捨てる。 */
export function parseConnectors(connectors: unknown): ConnectorInfo[] {
  if (!Array.isArray(connectors)) return []
  const out: ConnectorInfo[] = []
  for (const item of connectors) {
    if (!isRecord(item) || typeof item.name !== 'string' || !item.name) continue
    const installed = item.status === 'installed'
    const declared = installed && Array.isArray(item.declared_settings) ? item.declared_settings : []
    out.push({
      name: item.name,
      installed,
      detailCode: typeof item.detail_code === 'string' ? item.detail_code : null,
      provides: installed && Array.isArray(item.provides) ? item.provides.filter((v): v is string => typeof v === 'string') : [],
      settings: declared.map(parseSpec).filter((spec): spec is ConnectorSettingSpec => spec !== null),
    })
  }
  return out
}

export function listConnectors(repoRoot: string): Promise<ConnectorInfo[]> {
  return spawnOneShot(
    repoRoot,
    ['connector', 'list', '--json'],
    'doggies connector list closed without emitting a result',
    (envelope) => (envelope.event === 'connectors_listed' ? { value: parseConnectors(envelope.payload.connectors) } : undefined),
  )
}

/** 会話を取り込める connector が 1 つでも入っているか（#164）。 */
export const canFetchConversations = (connectors: ConnectorInfo[]): boolean =>
  connectors.some((c) => c.installed && c.provides.includes('conversations'))

/** 入力欄の初期値。string は現在値、boolean はチェック、secret は常に ""（＝変更なし。現在値は伏せ字で別に出す）。 */
export function initialConnectorSettings(
  connectors: ConnectorInfo[],
  current: Record<string, string | null>,
): Record<string, string | boolean> {
  const values: Record<string, string | boolean> = {}
  for (const spec of connectors.flatMap((c) => c.settings)) {
    const value = current[spec.key] ?? null
    values[spec.key] = spec.type === 'boolean' ? value === 'true' : spec.secret ? '' : (value ?? '')
  }
  return values
}

/**
 * 保存する key と値（変わったものだけ）。secret の空欄は「変更なし」なので書かない。
 * org 層の項目は org の指定の有無にかかわらず書く（org 未指定の project は既定の所属に保存される・#3147）。
 */
export function changedConnectorSettings(
  specs: ConnectorSettingSpec[],
  initial: Record<string, string | boolean>,
  form: Record<string, string | boolean>,
): { spec: ConnectorSettingSpec; value: string }[] {
  const out: { spec: ConnectorSettingSpec; value: string }[] = []
  for (const spec of specs) {
    const next = form[spec.key]
    if (spec.type === 'boolean') {
      if (next !== initial[spec.key]) out.push({ spec, value: next ? 'true' : 'false' })
      continue
    }
    const text = typeof next === 'string' ? next.trim() : ''
    if (spec.secret ? text !== '' : text !== initial[spec.key]) out.push({ spec, value: text })
  }
  return out
}
