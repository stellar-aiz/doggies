// チャットで自分が送ったメンションを受け取り、Husky の下書きを並べ、確かめた文だけを送る（#177 第 3 段）。
// 状態の意味・二重の返事の防止・送る文の検査は CLI（commands/husky/mention_reply.py）が正本で、ここは起動と解釈だけ。
import type { ConnectorInfo } from './connectors'
import type { DoggiesHandle, HuskyMentionReceived, SpawnDoggiesOptions } from './doggies'
import { spawnOneShot } from './doggies-oneshot'
import { spawnLlmDoggies } from './llm-backend'

export type MentionStatus = 'waiting' | 'answering' | 'draft' | 'sending' | 'sent' | 'unconfirmed' | 'failed' | 'discarded'
/** `doggies husky mentions --json` の 1 行。 */
export type Mention = {
  id: string
  connector: string
  sha256: string
  at: string
  text: string
  thread_messages: number
  status: MentionStatus
  question: string | null
  answer: string | null
  sent_text: string | null
  sources: string[]
  reason: string | null
}
export type MentionAction = 'send' | 'resend' | 'delivered' | 'discard'

/** 利用者の確認を待っている状態。タブと一覧の数字はこれを数える。 */
export const needsUser = (m: Mention): boolean => m.status === 'draft' || m.status === 'unconfirmed'

/** 画面に出すメンションの文。先頭の宛先 1 つ（doggies 自身。`<@U…>` のようにチャットの書式のまま届く）は読めないので省く。 */
export const mentionText = (m: Mention): string => m.text.replace(/^\s*<@[^<>]+>/, '').trim() || m.text.trim()

/** メンションを受け取って返事を送れる connector が 1 つでも入っているか。 */
export const canReceiveMentions = (connectors: ConnectorInfo[]): boolean =>
  connectors.some((c) => c.installed && c.provides.includes('mentions'))

/** 見に行く間隔。失敗が続く間は倍に延ばす（失敗した回は実行ログのフォルダが残るため）。 */
export const MENTION_INTERVAL_MS = 60_000
const MAX_INTERVAL_MS = 15 * 60_000
export const mentionDelay = (failures: number): number =>
  Math.min(MENTION_INTERVAL_MS * 2 ** Math.min(failures, 10), MAX_INTERVAL_MS)

/** 1 回の見回りの上限。CLI の上限（1 回 5 件、1 件に最長 6 分半）より長い。過ぎたら止めて、次の回に進む。 */
export const CHECK_LIMIT_MS = 40 * 60_000

/** ほかの処理が終わると変わる状態。何も無い回でも、これがあれば一覧を読み直す。 */
export const isMoving = (m: Mention): boolean => m.status === 'waiting' || m.status === 'answering' || m.status === 'sending'

/** 設定を直すまで、何度見に行っても同じ結果になる失敗。ほか（通信・時間切れなど）は間隔を延ばして続ける。 */
const NEEDS_SETUP = new Set([
  'no_user_id', 'user_id_undeclared', 'missing_settings', 'settings_unreadable', 'invalid', 'no_capability',
  'unsafe_path', 'auth_failed', 'permission_denied', 'destination_not_found', 'unsupported', 'invalid_request',
])

export type MentionCheck =
  | { outcome: 'quiet' | 'answered' }
  /** この案件ではチャットの設定をしていない。画面には出さない。 */
  | { outcome: 'not_configured' }
  | { outcome: 'blocked' | 'failed' | 'no_result'; message: string | null }

/** 1 回の見回りの結末。`answering` は答えようとした件数、`finished` は終わりの行（無ければ途中で落ちた）。 */
export function judgeCheck(
  received: HuskyMentionReceived[], answering: number, finished: boolean | null, wireError: string | null,
): MentionCheck {
  const failed = received.filter((r) => !r.ok)
  const message = failed[0]?.message ?? wireError
  if (failed.length > 0 && failed.length === received.length && answering === 0) {
    if (failed.every((r) => r.detail_code === 'missing_settings' || r.detail_code === 'no_connector')) return { outcome: 'not_configured' }
    if (failed.every((r) => NEEDS_SETUP.has(r.detail_code ?? ''))) return { outcome: 'blocked', message }
  }
  if (finished === null) return { outcome: 'no_result', message }
  if (!finished) return { outcome: 'failed', message }
  return { outcome: answering > 0 ? 'answered' : 'quiet' }
}

/**
 * 新しいメンションを受け取り、下書きを作る（`husky answer-mentions --receive --json`）。送信はしない。
 * 受け取りは CLI の親が檻の外で、下書き作りは檻の中の子が行う。
 */
export function runAnswerMentions(
  options: Pick<SpawnDoggiesOptions, 'repoRoot' | 'onEvent' | 'onClose' | 'onError'> & { projectDir: string },
): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  spawnLlmDoggies({ ...options, args: ['husky', 'answer-mentions', '--receive', '--json', '--', options.projectDir] })
    .then((h) => {
      handle = h
      if (killRequested) void h.kill().catch(() => {})
    })
    .catch((e: unknown) => options.onError?.(e))
  return {
    cancel: () => {
      killRequested = true
      void handle?.kill().catch(() => {})
    },
  }
}

/**
 * 24 時間以内のメンションと下書き。読めない connector があれば失敗にする。空の一覧として返すと、確認を待っている行が
 * 黙って消えるため。チャットの設定をしていない connector は、ほかの行があれば数えない。
 */
export function listMentions(repoRoot: string, projectDir: string): Promise<Mention[]> {
  return spawnOneShot(
    repoRoot,
    ['husky', 'mentions', '--json', '--', projectDir],
    'doggies husky mentions closed without emitting a result',
    (envelope) => (envelope.event === 'husky_mentions_listed' ? readList(envelope.payload) : undefined),
  )
}

function readList({ mentions, errors }: { mentions: Mention[]; errors: { detail_code: string }[] }): { value: Mention[] } | { error: Error } {
  const failed = errors.find((e) => mentions.length === 0 || e.detail_code !== 'missing_settings')
  return failed ? { error: new Error(`husky mentions: ${failed.detail_code}`) } : { value: mentions }
}

export type MentionReply = { status: string | null; reason: string | null; message: string | null }

/** 送る・片付ける。`text` は画面に出ている文で、argv に載せず標準入力で渡す。行わなかったときは `reason` が入る。 */
export function replyMention(repoRoot: string, projectDir: string, mention: Mention, action: MentionAction, text: string): Promise<MentionReply> {
  return spawnOneShot(
    repoRoot,
    ['husky', 'reply-mention', '--connector', mention.connector, '--sha256', mention.sha256, '--action', action, '--json', '--', projectDir, mention.id],
    'doggies husky reply-mention closed without emitting a result',
    (envelope) => (envelope.event === 'husky_mention_replied' ? { value: envelope.payload } : undefined),
    action === 'send' || action === 'resend' ? { stdinLine: JSON.stringify({ text }) } : {},
  )
}
