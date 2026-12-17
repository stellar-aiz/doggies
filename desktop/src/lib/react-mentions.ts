// チャットで自分が送ったメンションへの下書きを並べ、確かめた文だけを送る（#177 第 4 段）。
// 受け取り・渡す先の決定・下書き作り・見に行く間隔は CLI の `react watch`（commands/react/watch.py）が持ち、状態の意味・
// 二重の返事の防止・送る文の検査は `react reply`（commands/react/reply.py）が正本。ここは起動と解釈だけ。
// どの犬の下書きも同じ形で扱うので、犬の名前を持たない。
import type { ConnectorInfo } from './connectors'
import { spawnDoggies, type DoggiesEnvelope, type DoggiesHandle, type SpawnDoggiesOptions } from './doggies'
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
  /**
   * 即時返答（#177 第 5 段）の結果。`sent` は確かめずに自動で送った。ほかは即時返答にしていたが自動では送らず、確認に回した
   * 理由（`react watch` が決める）。即時返答にしていなかったときと、利用者がもう片付けていたときは null。
   */
  auto: MentionAuto | null
}
export type MentionAuto =
  | 'sent' | 'before_switch' | 'too_late' | 'connection_changed' | 'checks_failed' | 'send_failed' | 'mode_changed' | 'stopped'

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
  /** 止める。止めた後も `onClose` は来る。 */
  stop: () => void
  /** 即時返答（確かめずに送る）を切り替える。起動の途中なら、起動したときに送る。効いたかは `onMode` で知らせる。 */
  setInstant: (instant: boolean) => void
}

/**
 * モードの 1 行を書いてから、watch が `react_mode` で効いたモードを返すまで待つ間。起動直後の 1 行は Python の起動を含む。
 * 返事が来ないか値が違えば、watch のモードが分からないので止める（予定外の終わりとして、確認モードで起動し直す）。
 */
export const MODE_ACK_MS = 30_000

/**
 * 止めるときに `{"command":"stop"}` を送ってから、終わるのを待つ間。watch は標準入力が閉じたのと同じに止まり、答えを作っている
 * 犬を止めてその回を数えずに 1 秒かからず終わる。受け取り・送信の通信の途中ならそれを待つが、そこで強く止めても数え違いは
 * 起きない。
 */
export const STOP_GRACE_MS = 5_000

const modeLine = (instant: boolean) => JSON.stringify({ command: 'mode', instant })

/**
 * 案件 1 つの `react watch` を起動する。標準入力は閉じずに持ち（watch は標準入力が閉じても終わるので、Desktop が落ちても
 * 残らない）、JSON の 1 行で指示を送る。起動直後の 1 行で即時返答かを渡す。止めるときは stop の 1 行で頼み、
 * {@link STOP_GRACE_MS} 待っても終わらなければプロセスツリーごと止める（強く止めると、答えを作っている途中のメンションが 1 回
 * 失敗として数えられる）。どの OS でも同じ止め方。答えを作る犬が LLM を使うので、LLM の鍵を渡す。watch 自身は
 * `--backend` を受け取らない（犬が設定から決める）ので、`spawnLlmDoggies` ではなく鍵だけを決めて起動する。
 * `onStarted` は起動できたときに、渡した LLM の名前で呼ぶ。起動できなければ `onError`。起動する前に止めたときも
 * `onClose`（code は null）を呼ぶので、呼び手は終わりを必ず 1 回受け取る。
 */
export function runReactWatch(options: Pick<SpawnDoggiesOptions, 'repoRoot' | 'onEvent' | 'onClose' | 'onError'> & {
  projectDir: string
  /** 起動するときのモード。 */
  instant: boolean
  onStarted?: (backend: SecretCapability) => void
  /** watch が返した、効いているモード。 */
  onMode?: (instant: boolean) => void
  /**
   * モードを確かめられなかった（書けない・返事が無い・値が違う）。`reason` は `write_failed` / `no_reply` / `mismatch`。
   * このあと watch を止めるので、`onClose` が来る。
   */
  onModeLost?: (reason: 'write_failed' | 'no_reply' | 'mismatch') => void
}): ReactWatchRun {
  let handle: DoggiesHandle | null = null
  let stopped = false
  let closed = false
  let lost = false
  let instant = options.instant
  let grace: ReturnType<typeof setTimeout> | undefined
  // 書いた順のモード（起動の 1 行の分を含む）。watch は 1 行ごとに 1 つ、同じ順で返す
  const awaiting: boolean[] = []
  let ackTimer: ReturnType<typeof setTimeout> | undefined
  // 起動が終わる前に分かったときは、起動したところで止める
  const loseMode = (reason: 'write_failed' | 'no_reply' | 'mismatch') => {
    clearTimeout(ackTimer)
    if (lost || closed || stopped) return
    lost = true
    options.onModeLost?.(reason)
    if (handle) void handle.kill().catch(() => {})
  }
  const waitAck = () => {
    clearTimeout(ackTimer)
    ackTimer = setTimeout(() => loseMode('no_reply'), MODE_ACK_MS)
  }
  const acked = (got: unknown) => {
    if (lost) return
    const want = awaiting.shift()
    if (want === undefined || got !== want) return loseMode('mismatch')
    if (awaiting.length > 0) return
    clearTimeout(ackTimer)
    options.onMode?.(want)
  }
  // モードを書けなければ、確認モードに戻せないかもしれないので止める（予定外の終わりとして起動し直す）
  const send = (h: DoggiesHandle, next: boolean) => {
    awaiting.push(next)
    waitAck()
    void h.writeLine(modeLine(next)).catch(() => loseMode('write_failed'))
  }
  const terminate = (h: DoggiesHandle) => {
    clearTimeout(ackTimer)
    const kill = () => { if (!closed) void h.kill().catch(() => {}) }
    void h.writeLine(JSON.stringify({ command: 'stop' })).catch(kill)
    grace = setTimeout(kill, STOP_GRACE_MS)
  }
  void resolveLlmBackend(options.repoRoot, options.projectDir)
    .then(async (backend) => {
      if (stopped) return options.onClose?.({ code: null, signal: null })
      const first = instant
      awaiting.push(first)
      handle = await spawnDoggies({
        repoRoot: options.repoRoot,
        args: ['react', 'watch', '--json', '--', options.projectDir],
        secretCapabilities: [backend],
        stdinLine: modeLine(first),
        onEvent: (envelope) => {
          if (envelope.event === 'react_mode') acked(envelope.payload.instant)
          options.onEvent?.(envelope)
        },
        onClose: (result) => {
          closed = true
          clearTimeout(grace)
          clearTimeout(ackTimer)
          options.onClose?.(result)
        },
        onError: options.onError,
      })
      if (stopped) return terminate(handle)
      if (lost) return void handle.kill().catch(() => {})
      if (awaiting.length > 0) waitAck()
      options.onStarted?.(backend)
      // 起動している間に切り替えたら、今のモードを送り直す
      if (instant !== first) send(handle, instant)
    })
    .catch((e: unknown) => options.onError?.(e))
  return {
    stop: () => {
      if (stopped) return
      stopped = true
      if (handle) terminate(handle)
    },
    setInstant: (next) => {
      if (next === instant) return
      instant = next
      if (handle && !stopped) send(handle, next)
    },
  }
}

/** チャットの設定をしていない connector の分類。一覧ではほかの行があっても無くても数えない。 */
const NOT_CONFIGURED = new Set(['missing_settings', 'no_connector'])

/** `react list` の結果。`unreadable` は読めなかった connector がある（その connector の行は入っていない）。 */
export type MentionListing = { mentions: Mention[]; unreadable: boolean }

/**
 * 24 時間以内のメンションと下書き。読めない connector があっても、読めた connector の行は返し、読めなかったことを
 * `unreadable` で知らせる（知らせずに返すと、確認を待っている行が黙って消える）。チャットの設定をしていない connector は数えない。
 */
export function listMentions(repoRoot: string, projectDir: string): Promise<MentionListing> {
  return spawnOneShot(
    repoRoot,
    ['react', 'list', '--json', '--', projectDir],
    'doggies react list closed without emitting a result',
    (envelope) => (envelope.event === 'react_listed' ? readList(envelope.payload) : undefined),
  )
}

function readList({ mentions, errors }: Extract<DoggiesEnvelope, { event: 'react_listed' }>['payload']): { value: MentionListing } {
  return { value: { mentions, unreadable: errors.some((e) => !NOT_CONFIGURED.has(e.detail_code)) } }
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
