// チャットで自分が送ったメンションへの下書きを並べ、確かめた文だけを送る（#177 第 4 段）。
// 受け取り・渡す先の決定・下書き作り・見に行く間隔は CLI の `react watch`（commands/react/watch.py）が持ち、状態の意味・
// 二重の返事の防止・送る文の検査は `react reply`（commands/react/reply.py）が正本。ここは起動と解釈だけ。
// どの犬の下書きも同じ形で扱うので、犬の名前を持たない。
import type { ConnectorInfo } from './connectors'
import { spawnDoggies, type DoggiesEnvelope, type SpawnDoggiesOptions } from './doggies'
import { spawnOneShot } from './doggies-oneshot'
import { resolveLlmBackend } from './llm-backend'
import type { SecretCapability } from './secrets'

export type MentionStatus = 'waiting' | 'answering' | 'draft' | 'sending' | 'sent' | 'unconfirmed' | 'failed' | 'discarded'
/** `doggies react list --json` の 1 行（commands/react/reply.py の `_row`）。 */
export type Mention = {
  id: string
  connector: string
  sha256: string
  at: string
  text: string
  /** メンションの宛先と `/名前` を除いた依頼。 */
  request: string
  /** 答えを作った犬の id。案内の文や、まだ答えていないときは null。 */
  dog: string | null
  route: string | null
  thread_messages: number
  status: MentionStatus
  question: string | null
  thread_notes: string[]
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

/**
 * watch の状態（`react_status`）。`not_configured` はこの案件でチャットの設定をしていない（画面に出さない）、
 * `busy` は同じ案件の watch がほかで動いている、`blocked` は設定を直すまで同じ結果、`retrying` は watch が間隔を
 * 延ばして続けている。
 */
export type ReactWatchState = 'watching' | 'busy' | 'not_configured' | 'blocked' | 'retrying'
export type ReactStatus = { state: ReactWatchState; detail_code: string | null; message: string | null }

export type ReactWatchRun = {
  /** プロセスツリーごと止める。止めた後も `onClose` は来る。 */
  stop: () => void
}

/**
 * 案件 1 つの `react watch` を起動する。標準入力は閉じずに持ち、止めるときはプロセスツリーごと止める（watch は標準入力が
 * 閉じても終わるので、Desktop が落ちても残らない）。答えを作る犬が LLM を使うので、LLM の鍵を渡す。watch 自身は
 * `--backend` を受け取らない（犬が設定から決める）ので、`spawnLlmDoggies` ではなく鍵だけを決めて起動する。
 * `onStarted` は起動できたときに、渡した LLM の名前で呼ぶ。起動できなければ `onError`。起動する前に止めたときも
 * `onClose`（code は null）を呼ぶので、呼び手は終わりを必ず 1 回受け取る。
 */
export function runReactWatch(options: Pick<SpawnDoggiesOptions, 'repoRoot' | 'onEvent' | 'onClose' | 'onError'> & {
  projectDir: string
  onStarted?: (backend: SecretCapability) => void
}): ReactWatchRun {
  let handle: { kill: () => Promise<void> } | null = null
  let stopped = false
  void resolveLlmBackend(options.repoRoot, options.projectDir)
    .then(async (backend) => {
      if (stopped) return options.onClose?.({ code: null, signal: null })
      handle = await spawnDoggies({
        repoRoot: options.repoRoot,
        args: ['react', 'watch', '--json', '--', options.projectDir],
        secretCapabilities: [backend],
        onEvent: options.onEvent,
        onClose: options.onClose,
        onError: options.onError,
      })
      if (stopped) void handle.kill().catch(() => {})
      else options.onStarted?.(backend)
    })
    .catch((e: unknown) => options.onError?.(e))
  return {
    stop: () => {
      stopped = true
      void handle?.kill().catch(() => {})
    },
  }
}

/** チャットの設定をしていない connector の分類。一覧ではほかの行があっても無くても数えない。 */
const NOT_CONFIGURED = new Set(['missing_settings', 'no_connector'])

/**
 * 24 時間以内のメンションと下書き。読めない connector があれば失敗にする。空の一覧として返すと、確認を待っている行が
 * 黙って消えるため。チャットの設定をしていない connector は数えない。
 */
export function listMentions(repoRoot: string, projectDir: string): Promise<Mention[]> {
  return spawnOneShot(
    repoRoot,
    ['react', 'list', '--json', '--', projectDir],
    'doggies react list closed without emitting a result',
    (envelope) => (envelope.event === 'react_listed' ? readList(envelope.payload) : undefined),
  )
}

function readList({ mentions, errors }: Extract<DoggiesEnvelope, { event: 'react_listed' }>['payload']): { value: Mention[] } | { error: Error } {
  const failed = errors.find((e) => !NOT_CONFIGURED.has(e.detail_code))
  return failed ? { error: new Error(`react list: ${failed.detail_code}`) } : { value: mentions }
}

/** `react reply --json` の結果。行わなかったときは `reason` と画面の文 `message` が入る。 */
export type MentionReply = { status: string | null; reason: string | null; message: string | null }

/** 送る・片付ける。`text` は画面に出ている文で、argv に載せず標準入力で渡す。 */
export function replyMention(repoRoot: string, projectDir: string, mention: Mention, action: MentionAction, text: string): Promise<MentionReply> {
  return spawnOneShot(
    repoRoot,
    ['react', 'reply', '--connector', mention.connector, '--sha256', mention.sha256, '--action', action, '--json', '--', projectDir, mention.id],
    'doggies react reply closed without emitting a result',
    (envelope) => (envelope.event === 'react_replied' ? { value: envelope.payload } : undefined),
    action === 'send' || action === 'resend' ? { stdinLine: JSON.stringify({ text }) } : {},
  )
}
