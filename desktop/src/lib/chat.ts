// Single-turn adapter for Shepherd correct.
import { type DoggiesEnvelope, type DoggiesHandle } from './doggies'
import { spawnLlmDoggies } from './llm-backend'

export type ChatResult = {
  /** 次ターンの `--resume` に渡す session id。 */
  sessionId: string
  /** アシスタント応答本文（Markdown）。 */
  text: string
  /**
   * 今ターンが対象議事録を書き換えたか（#1382）。shepherd correct のみが載せる。
   * `true`=更新された / `false`=変更なし / `null`=判定不能 / `undefined`=この verb は報告しない。
   */
  minutesChanged?: boolean | null
  /**
   * ターン終了時点の対象議事録のプロジェクト相対パス（#1463）。shepherd correct のみが載せる。
   * リネームが起きたターンでは、渡した `minutesPath` と異なる新しいパスが返る。
   */
  minutesPath?: string
}

/**
 * 1 ターンの実行ハンドル（#1005）。`promise` はプロセスが閉じた時点の最後の turn_completed で resolve する応答、
 * `cancel` は停止ボタンから呼ぶ。kill の実体は共有 spawn 層（spawnDoggies が返す
 * DoggiesHandle.kill → Rust kill_process_tree）にあり、ここは配管に徹する。
 */
export type ChatRun = {
  promise: Promise<ChatResult>
  /** doggies プロセスツリーを強制終了する。spawn 完了前に呼ばれても取りこぼさない。 */
  cancel: () => void
}

export interface RunChatOptions {
  repoRoot: string
  /** 対象プロジェクトの絶対パス（doggies 実行の cwd になる）。 */
  projectDir: string
  prompt: string
  /** 前ターンの `ChatResult.sessionId`。省略時は新規会話。 */
  resumeSessionId?: string
  /**
   * ターン実行中の tool 呼び出し（`tool_activity`、#1036）を受け取る進捗コールバック。
   * 重いターン（数分）でも UI が「今何をしているか」を表示し、フリーズと区別できる。
   */
  onActivity?: (activity: { tool: string; hint?: string }) => void
  /**
   * セッションタイトル（`session_titled`、#1963）を受け取るコールバック。会話の初回ターンで
   * 本体ターンの前に 1 回だけ届く（生成に失敗したターンでは届かない）。UI はこれでセッション
   * 一覧の行名と Agent 稼働一覧の補助表記を、生プロンプトの切り出しから要約へ差し替える。
   */
  onTitle?: (title: string) => void
  /**
   * 起動前の予告（`preflight_warning`、#1402 / #1976）を受け取るコールバック。ターンを消費する
   * 前に届き、ランは止まらない。会話に残して後から読み返せるようにする（Claude 長命トークンの
   * 未設定など、放置すると長いターンが認証エラーで全損する条件がここに出る）。
   */
  onPreflightWarning?: (warning: { impact: string; remedy: string }) => void
}

export interface RunShepherdCorrectOptions extends RunChatOptions {
  /** 編集対象の議事録のプロジェクト相対パス（`1_Communication/Minutes/YYYYMMDD_*.md`）。 */
  minutesPath: string
  /**
   * この会話の不変な identity（#1998）。CLI 側の confined session tmp のキーになり、
   * `--resume` がこれを辿る。**minutesPath を使ってはいけない**: リネーム（#1463）で
   * パスが変わると session tmp が別ディレクトリになり、以降の resume が
   * `No conversation found with session ID` で落ちる。会話に紐づく不変値
   * （`minutes-correct-chat` の `chatKey` = 開いた時点の相対パス）を渡す。
   */
  conversationKey: string
}

/** 議事録メンテ（シェパード correct）の 1 ターン。指定した議事録 1 本を対話で更新する（#1277）。 */
export function runShepherdCorrect(options: RunShepherdCorrectOptions): ChatRun {
  // --minutes-path / --conversation-key は projectDir と同じくフラグ値。runChatCommand が `--` の前に確定させる。
  return runChatCommand(['shepherd', 'correct'], options, [
    '--minutes-path',
    options.minutesPath,
    '--conversation-key',
    options.conversationKey,
  ])
}

function runChatCommand(command: string[], options: RunChatOptions, extraFlags: string[] = []): ChatRun {
  // spawn は非同期なので、停止ボタンが spawn 完了前に押される可能性がある。
  // handle が届く前に cancel されたら killRequested を立て、handle 到着時に即 kill する。
  let handle: DoggiesHandle | null = null
  let killRequested = false
  const cancel = () => {
    killRequested = true
    // 失敗（既に終了済み等）は握りつぶす。停止はハード kill の best-effort。
    void handle?.kill().catch(() => {})
  }

  // 結果はプロセスが閉じた時点で確定する（#2319）。1 回の起動で turn_completed が何度出ても
  // 最後の 1 つを採り、最初の 1 つで確定させない。turn_completed より前の error はその場で reject
  // する（従来どおり）。turn_completed の後の error は応答を無効にしない（従来も resolve 済みで無視）。
  // Promise は一度 settle すると以降の resolve/reject を無視する（ECMAScript 仕様）。
  const promise = new Promise<ChatResult>((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    let latest: ChatResult | null = null
    const args = [...command, '--json', '--prompt', options.prompt]
    if (options.resumeSessionId) args.push('--resume', options.resumeSessionId)
    // verb 固有のフラグ（例: shepherd correct の --minutes-path）を `--` の前に足す。
    args.push(...extraFlags)
    // ユーザーが選んだ任意パスなので `--` より前に flag を確定させ、`-` 始まりの
    // パスが click に option として誤認されないようにする（argument injection 対策）。
    args.push('--', options.projectDir)
    void spawnLlmDoggies({
          repoRoot: options.repoRoot,
          projectDir: options.projectDir,
          args,
          onEvent: (envelope: DoggiesEnvelope) => {
            if (envelope.event === 'turn_completed') {
              latest = {
                sessionId: envelope.payload.session_id,
                text: envelope.payload.text,
                minutesChanged: envelope.payload.minutes_changed,
                minutesPath: envelope.payload.minutes_path,
              }
            } else if (envelope.event === 'tool_activity') {
              options.onActivity?.({ tool: envelope.payload.tool ?? "", hint: envelope.payload.input_hint ?? undefined })
            } else if (envelope.event === 'session_titled') {
              options.onTitle?.(envelope.payload.title)
            } else if (envelope.event === 'preflight_warning') {
              options.onPreflightWarning?.({ impact: envelope.payload.impact, remedy: envelope.payload.remedy })
            } else if (envelope.event === 'error') {
              if (!latest) reject(new Error(envelope.payload.message))
            }
          },
          onClose: () => {
            if (latest) resolve(latest)
            else reject(new Error(`doggies ${command.join(' ')} closed without emitting turn_completed`))
          },
          onError: fail,
        })
      .then((h) => {
        handle = h
        // spawn 完了前に停止された場合はここで落とす。
        if (killRequested) void h.kill().catch(() => {})
      })
      .catch(fail)
  })

  return { promise, cancel }
}
