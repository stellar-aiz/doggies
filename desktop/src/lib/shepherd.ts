import { UiError } from "@/lib/ui-message"
// doggies shepherd listen/join（#1045）の起動ラッパーと、シェパードペインが使う
// 周辺 I/O（lead 実行 / 録音一覧）。議事録一覧とプロジェクトファイル読み書きは
// 犬に依らない共有経路として project-files.ts に住む（#1134 で移設）。
//
// listen/join は husky chat（chat.ts）と違い「1 spawn = 1 会議セッション」の
// 長寿命ストリーム。turn_completed 相当の単一終端イベントは無く、transcript_appended /
// advice_produced 等が会議中流れ続けるため、Promise ではなく onEvent への relay に徹する
// （イベントの解釈・状態機械はシェパードペイン側が持つ。例外は停止の制御チャネルに使う
// session_ts の捕捉だけ。#1699）。
//
// 停止は host 停止センチネル（`doggies shepherd stop`）1 段だけで、時間ベースの自動 kill は
// 持たない（#1728）。Windows では taskkill の WM_CLOSE がコンソールプロセスに届かないため、
// センチネルが唯一の graceful 経路になる。停止要求から自然終了までの区間（音声を畳む →
// worker teardown → 議事録生成）は所要時間に上限が無く、どんな猶予秒数でも生きている host を
// 追い越して kill するため。畳めないまま止まったときの出口はユーザーの「強制終了」だけで、
// シェパードペインが議事録生成中もその導線を出す。

import { invoke } from '@tauri-apps/api/core'
import {
  spawnDoggies,
  type DoggiesHandle,
  type DoggiesPostMeetingExtraStep,
  type DoggiesRecording,
  type SpawnDoggiesOptions,
} from './doggies'
import { recordAppDiagnostic, type AppDiagnostic } from './app-log'
import { audioDeviceArgs, type AudioSelection, type SelectAudio } from './shepherd-audio'
import { readProjectFile } from './project-files'
import { resolveLlmBackend, spawnLlmDoggies } from './llm-backend'

export type ShepherdBackend = 'claude' | 'codex'

const selectedBackend = resolveLlmBackend

function recordBackend(operation: string, backend: ShepherdBackend, secretsRequested: boolean): void {
  recordAppDiagnostic({ event: 'shepherd_backend', operation, llm_backend: backend, secrets_requested: secretsRequested })
}

/** 会議セッションの実行ハンドル。stop = graceful（議事録あり）、kill = 強制終了。 */
export type ListenRun = {
  stop: (reason?: AppDiagnostic['reason']) => void
  kill: (reason?: AppDiagnostic['reason']) => void
  selectAudio?: SelectAudio
  chat?: (question: string) => Promise<void>
}

/** 文字起こし言語（`--lang`）。CLI の `SUPPORTED_LANGUAGES`（domain/shepherd/types.py）の鏡。 */
export type ShepherdLanguage = 'ja' | 'en'

/** `--lang` 未指定時の既定。CLI の `DEFAULT_LANGUAGE` と一致させる（#1732）。 */
export const DEFAULT_SHEPHERD_LANGUAGE: ShepherdLanguage = 'ja'

export interface RunShepherdListenOptions extends Pick<SpawnDoggiesOptions, 'repoRoot' | 'onEvent' | 'onClose' | 'onError'> {
  /** 対象プロジェクトの絶対パス。 */
  projectDir: string
  /** オンライン会議の URL。指定時は `shepherd join`、省略時は `shepherd listen`（ローカルマイク）。 */
  joinUrl?: string
  audioSelection?: AudioSelection
  /** 文字起こし言語（`--lang`）。省略時は CLI 既定と同じ `ja`（#1732）。 */
  language?: ShepherdLanguage
  /** 起動時に確定した backend。会議直後の別 spawn に同じ値を渡す。 */
  onBackendResolved?: (backend: ShepherdBackend) => void
}

export function runShepherdListen(options: RunShepherdListenOptions): ListenRun {
  // spawn は非同期なので、停止が spawn 完了前に要求される可能性がある（order.ts と同型）。
  let handle: DoggiesHandle | null = null
  let stopRequested = false
  let killRequested = false
  // graceful 停止（`shepherd stop`）に渡すセッション ID。listen_started wire が運ぶ（#1699）。
  let sessionTs: string | null = null
  // 会議後処理に入ったか。強制終了をまず中断要求にする区間（#2892）。
  let postMeeting = false
  let closed = false
  const childId = crypto.randomUUID()
  const operation = options.joinUrl ? 'shepherd_join' : 'shepherd_listen'

  // ユーザーが選んだ任意パス / 貼り付けた URL は `--` より後ろに置き、`-` 始まりの
  // 値が click に option として誤認されないようにする（argument injection 対策）。
  // `--lang`（#1732）は option なので必ず `--` より前に置く。未指定でも既定値を明示で渡す（CLI 既定と
  // 同値なので挙動は変わらず、引数構築が分岐なしの 1 形になる）。会議中の助言の `--advice` は
  // #3185 で CLI から無くなった。
  const langFlag = ['--lang', options.language ?? DEFAULT_SHEPHERD_LANGUAGE]
  const control = !options.joinUrl && import.meta.env.TAURI_ENV_PLATFORM === 'windows'
  const audioFlags = control ? ['--audio-control', ...audioDeviceArgs(options.audioSelection)] : []
  const args = options.joinUrl
    ? ['shepherd', 'join', '--json', '--backyard-chat', ...langFlag, '--dir', options.projectDir, '--', options.joinUrl]
    : ['shepherd', 'listen', '--json', '--backyard-chat', ...langFlag, ...audioFlags, '--', options.projectDir]

  void selectedBackend(options.repoRoot, options.projectDir).then((backend) => {
    if (stopRequested || killRequested) {
      options.onClose?.({ code: stopRequested && !killRequested ? 0 : null, signal: killRequested ? 9 : null })
      return null
    }
    options.onBackendResolved?.(backend)
    recordBackend(operation, backend, true)
    return spawnLlmDoggies({
      repoRoot: options.repoRoot,
      projectDir: options.projectDir,
      backend,
      args,
      diagnosticId: childId,
      onEvent: (envelope) => {
        if (envelope.event === 'listen_started') {
          sessionTs = envelope.payload.session_ts
          recordAppDiagnostic({ event: 'listen_session', operation, child_id: childId, session: sessionTs })
          // アプリ終了時に Rust が停止を要求できるよう台帳へ載せる（#2873）。解除は子の終了時（onClose）。
          registerListenSession(childId, options.projectDir, sessionTs)
        }
        if (envelope.event === 'post_meeting_started') postMeeting = true
        options.onEvent(envelope)
      },
      onClose: (result) => {
        closed = true
        recordAppDiagnostic({ event: 'child_close', operation, child_id: childId, session: sessionTs, code: result.code, signal: result.signal })
        // 停止ボタンの時点では解除しない: 停止後も同じプロセスが議事録生成まで走る（#2873）。
        if (sessionTs) unregisterListenSession(childId, sessionTs)
        options.onClose?.(result)
      },
      onError: options.onError,
    })
  })
    .then((h) => {
      if (!h) return
      handle = h
      if (killRequested) void h.kill().catch(() => {})
      else if (stopRequested) void h.terminate().catch(() => {})
    })
    .catch((e: unknown) => {
      options.onError?.(e)
      options.onClose?.({ code: null, signal: null })
    })

  return {
    selectAudio: control ? async (source, device_id) => {
      if (!handle?.writeJson || stopRequested || killRequested || postMeeting || closed) {
        throw new UiError('音源を変更できませんでした')
      }
      await handle.writeJson({ source, device_id })
    } : undefined,
    chat: (question: string) => {
      if (!sessionTs || stopRequested || killRequested) return Promise.reject(new UiError('会議チャットは利用できません'))
      return new Promise<void>((resolve, reject) => {
        let detail = ''
        spawnDoggies({
          secretCapabilities: [],
          repoRoot: options.repoRoot,
          args: ['shepherd', 'chat', '--session-ts', sessionTs!, '--', options.projectDir],
          stdinLine: JSON.stringify({ question }),
          onEvent: () => {},
          onUnparseableLine: (line) => { detail = line },
          onClose: ({ code }) => code === 0 ? resolve() : reject(detail ? new Error(detail) : new UiError('質問を送信できませんでした。会議の状態を確認してください。')),
          onError: reject,
        }).catch(reject)
      })
    },
    stop: (reason = 'programmatic') => {
      if (stopRequested) return
      stopRequested = true
      recordAppDiagnostic({ event: 'listen_stop', operation, child_id: childId, session: sessionTs, reason })
      // Windows で唯一 graceful に届く経路。送ったらあとは自然終了を待つだけで、経過時間を
      // 根拠にした terminate / kill は撃たない（#1728）。畳めないまま止まったときの出口は
      // ユーザーの「強制終了」＝ kill() だけ。
      //
      // listen_started 前はセッション未確定でセンチネルを書けないため terminate へ降格する。
      // この区間はまだ録音も議事録生成も始まっていないので、SIGTERM で失うものが無い。
      if (!sessionTs) {
        void handle?.terminate().catch(() => {})
        return
      }
      // 送れなくても待つだけ（fire-and-forget）。会議は畳まれないので、ユーザーが「強制終了」を押す経路に委ねる（#1728）。
      requestRecordingStop({ repoRoot: options.repoRoot, projectDir: options.projectDir, sessionTs }).catch(() => {})
    },
    kill: (reason = 'programmatic') => {
      killRequested = true
      recordAppDiagnostic({ event: 'listen_kill', operation, child_id: childId, session: sessionTs, reason })
      // 会議後処理中は、まず中断を要求して止まっていた箇所を記録させる（#2892）。録音中は従来どおり即 kill。
      if (postMeeting && sessionTs) forceStop(options.repoRoot, options.projectDir, sessionTs, () => handle, () => closed)
      else void handle?.kill().catch(() => {})
    },
  }
}

/** 録音の台帳（Rust の `listen_registry`）への登録。失敗しても録音は止めず、診断だけ残す（#2873）。 */
function registerListenSession(childId: string, projectDir: string, sessionTs: string): void {
  invoke('register_listen_session', { childId, projectDir, sessionTs }).catch(() => {
    recordAppDiagnostic({ event: 'child_error', child_id: childId, session: sessionTs, error_type: 'error' })
  })
}

function unregisterListenSession(childId: string, sessionTs: string): void {
  invoke('unregister_listen_session', { childId }).catch(() => {
    recordAppDiagnostic({ event: 'child_error', child_id: childId, session: sessionTs, error_type: 'error' })
  })
}

/** 中断要求から kill までの猶予。host と子がスタックを書き、子を止めて終わるのに要る時間（#2892）。 */
export const FORCE_STOP_GRACE_MS = 15_000

/**
 * 会議後処理の強制終了（#2892）。`shepherd abort` で中断を要求し、host と子に止まっていた箇所を
 * RunLog へ書かせてから終わらせる。猶予内に終わらなければ従来どおりプロセスツリーを kill する
 * （host が固まっていて中断を処理できない場合の出口。止める判断自体は利用者のもの＝#1728 の範囲内）。
 */
function forceStop(
  repoRoot: string,
  projectDir: string,
  sessionTs: string,
  handle: () => DoggiesHandle | null,
  isClosed: () => boolean,
): void {
  requestPostMeetingAbort(repoRoot, projectDir, sessionTs)
  setTimeout(() => {
    if (!isClosed()) void handle()?.kill().catch(() => {})
  }, FORCE_STOP_GRACE_MS)
}

function requestPostMeetingAbort(repoRoot: string, projectDir: string, sessionTs: string): void {
  void spawnDoggies({
    secretCapabilities: [],
    repoRoot,
    args: ['shepherd', 'abort', '--session-ts', sessionTs, '--', projectDir],
    diagnosticSession: sessionTs,
    onEvent: () => {},
  }).catch(() => {})
}

/** 今この端末で録音中の会議 1 件（`shepherd active`。Issue #306）。 */
export type ActiveRecording = { projectDir: string; sessionTs: string; stopRequested: boolean; post?: import('./doggies').RecoveredPost }
export type ActiveRecordings = { recordings: ActiveRecording[]; uncheckedProjectDirs: string[] }

/**
 * 案件群で今録音中の会議を返す（Issue #306）。画面が読み込み直されて録音の子のハンドルを失っても、
 * 続いている録音を見つけ直すための経路。全案件を 1 回の起動で問い合わせる。
 * `uncheckedProjectDirs` は確かめられなかった案件（読めない等）。そこに録音が無いとは言えない。
 */
export function listActiveRecordings(options: { repoRoot: string; projectDirs: string[] }): Promise<ActiveRecordings> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      args: ['shepherd', 'active', '--json', '--', ...options.projectDirs],
      onEvent: (envelope) => {
        if (envelope.event !== 'active_recordings') return
        const { projects } = envelope.payload
        resolve({
          recordings: projects.flatMap((p) => [
            ...p.recordings.map((r) => ({
              projectDir: p.project_dir, sessionTs: r.session_ts, stopRequested: r.stop_requested,
            })),
            ...(p.processing ?? []).map(({ session_ts, ...post }) => ({
              projectDir: p.project_dir, sessionTs: session_ts, stopRequested: true, post,
            })),
          ]),
          uncheckedProjectDirs: projects.filter((p) => !p.checked).map((p) => p.project_dir),
        })
      },
      onClose: () => reject(new Error('doggies shepherd active closed without emitting a result')),
      onError: fail,
    }).catch(fail)
  })
}

/**
 * 録音の停止要求。`doggies shepherd stop`（#1699）で host 停止センチネルを書かせ、会議を畳んで
 * 議事録生成まで完走させる。desktop はファイルを直接書かず CLI subprocess に一本化する既存契約に沿う。
 * 送れたかを返し、失敗の扱いは呼ぶ側が決める（画面で起動した録音は待つだけ、見つけ直した録音は
 * 表示を残して再試行させる。Issue #306）。送れたことは録音の終了ではない。
 */
export function requestRecordingStop(options: { repoRoot: string; projectDir: string; sessionTs: string }): Promise<void> {
  return new Promise((resolve, reject) => {
    let detail = ''
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      args: ['shepherd', 'stop', '--session-ts', options.sessionTs, '--', options.projectDir],
      diagnosticSession: options.sessionTs,
      onEvent: () => {},
      onStderrLine: (line) => { if (line.startsWith('Error:')) detail = line },
      onClose: ({ code }) => code === 0
        ? resolve()
        : reject(detail ? new Error(detail) : new UiError('停止を要求できませんでした。もう一度お試しください。')),
      onError: reject,
    }).catch(reject)
  })
}

export interface RunShepherdLeadOptions {
  repoRoot: string
  projectDir: string
}

/**
 * `shepherd lead`（次回会議の事前準備）を 1 回実行する。完了すると
 * `1_Communication/LEADER.md` がプロジェクトに書かれるので、その内容を返す。
 * lead は `--json` を持たない one-shot コマンドのため、終了コードだけを見る。
 */
export function runShepherdLead(options: RunShepherdLeadOptions): { promise: Promise<string>; cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  const cancel = () => {
    killRequested = true
    void handle?.kill().catch(() => {})
  }
  const promise = new Promise<string>((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    void selectedBackend(options.repoRoot, options.projectDir).then((backend) => {
      if (killRequested) throw new Error('起動前に中止しました。')
      recordBackend('shepherd_lead', backend, true)
      return spawnLlmDoggies({
        repoRoot: options.repoRoot,
        projectDir: options.projectDir,
        backend,
        args: ['shepherd', 'lead', '--', options.projectDir],
        onEvent: () => {
          // lead は JSONL を出さない（stdout に人間向け出力が混ざることも無い前提だが、
          // 出ても無視してよい）。
        },
        onClose: ({ code }) => {
          if (code === 0) {
            readProjectFile(options.projectDir, '1_Communication/LEADER.md').then(resolve).catch(fail)
          } else {
            reject(new UiError("shepherd lead が終了コード {{value0}} で失敗しました", { value0: code }))
          }
        },
        onError: fail,
      })
    })
      .then((h) => {
        handle = h
        if (killRequested) void h.kill().catch(() => {})
      })
      .catch(fail)
  })
  return { promise, cancel }
}

/** 録音セッション（`.doggies/sessions/{ts}/`）1 件。`minutesRel === null` = 議事録化できていない録音。 */
export type Recording = {
  /** セッション ID（`YYYYMMDD-HHMMSS`）。regenerate に渡す鍵。 */
  sessionTs: string
  /** transcript.txt のバイト数。 */
  transcriptBytes: number
  /** transcript 先頭抜粋（中央プレビュー用。全文は transcript.txt が正）。 */
  preview: string
  /** セッション内の音声ファイル名（音声のみの録音なら preview は空。#1294）。 */
  audioFile: string | null
  /** 成功の記録にある議事録のプロジェクト相対パス（実在は保証しない）。未議事録なら null。 */
  minutesRel: string | null
  /** 今その録音を別の処理が持っているか（#2931）。確かめられなければ null（理由は CLI の stderr → applog）。 */
  busy: boolean | null
}

/**
 * 録音セッション一覧を新しい順で返す（`shepherd list-recordings --json`）。
 * transcript が非空の録音を全件返し、`minutesRel === null` が「議事録化が一度も成功していない録音」。
 * 一度成功した録音は、あとで議事録を改名・移動・削除しても null にならない（#568）。
 * 呼び出し側（シェパードペイン）が未議事録だけに絞って左レールの区切り下に並べる。
 */
export function listRecordings(options: { repoRoot: string; projectDir: string }): Promise<Recording[]> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      args: ['shepherd', 'list-recordings', '--json', '--', options.projectDir],
      onEvent: (envelope) => {
        if (envelope.event === 'recordings_listed') {
          resolve(
            envelope.payload.recordings.map((r: DoggiesRecording) => ({
              sessionTs: r.session_ts,
              transcriptBytes: r.transcript_bytes,
              preview: r.preview,
              audioFile: r.audio_file,
              minutesRel: r.minutes_rel,
              busy: r.busy ?? null,
            }))
          )
        }
      },
      onClose: () => reject(new Error('doggies shepherd list-recordings closed without emitting a result')),
      onError: fail,
    }).catch(fail)
  })
}

export interface RunRegenerateMinutesOptions
  extends Pick<SpawnDoggiesOptions, 'repoRoot' | 'onEvent' | 'onClose' | 'onError'> {
  /** 対象プロジェクトの絶対パス。 */
  projectDir: string
  /** やり直す録音セッション ID（`YYYYMMDD-HHMMSS`）。 */
  sessionTs: string
}

/**
 * 保存済み transcript から議事録生成をやり直す（`shepherd regenerate-minutes --json`）。
 * listen の post フェーズと同じ `post_meeting_started` / `minutes_written` / `post_meeting_failed`
 * を出すため、シェパードペインは既存の `handleEvent` をそのまま流用できる。`cancel()` は
 * プロジェクト切替・画面離脱時にプロセスツリーごと落とす（1〜2 分かかる LLM ターンを孤児化させない）。
 */
export function runRegenerateMinutes(options: RunRegenerateMinutesOptions): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  let closed = false
  void selectedBackend(options.repoRoot, options.projectDir).then((backend) => {
    if (killRequested) return null
    recordBackend('shepherd_regenerate_minutes', backend, true)
    return spawnLlmDoggies({
      repoRoot: options.repoRoot,
      projectDir: options.projectDir,
      backend,
      // session-ts は list-recordings が払い出した `YYYYMMDD-HHMMSS`（ユーザー入力ではない）。
      // それでもプロジェクトパスは `--` より後ろに置き argument injection を構造的に断つ。
      args: ['shepherd', 'regenerate-minutes', '--json', '--session-ts', options.sessionTs, '--', options.projectDir],
      onEvent: options.onEvent,
      onClose: (result) => {
        closed = true
        options.onClose?.(result)
      },
      onError: options.onError,
    })
  })
    .then((h) => {
      if (!h) return
      handle = h
      if (killRequested) void h.kill().catch(() => {})
    })
    .catch((e: unknown) => options.onError?.(e))
  return {
    cancel: () => {
      killRequested = true
      // 作り直しも会議後処理。中断を要求してから終わらせる（#2892）。起動前なら何も起きていないので kill だけ。
      if (handle) forceStop(options.repoRoot, options.projectDir, options.sessionTs, () => handle, () => closed)
    },
  }
}

export interface RunIngestOptions
  extends Pick<SpawnDoggiesOptions, 'repoRoot' | 'onEvent' | 'onClose' | 'onError'> {
  /** 対象プロジェクトの絶対パス。 */
  projectDir: string
  /** 取り込む文字起こしテキスト / 音声ファイルの絶対パス（右ツリーの 📎 選択由来）。 */
  filePath: string
}

/**
 * 外部の文字起こし / 音声ファイルを録音セッションとして取り込み、議事録を生成する
 * （`shepherd ingest --json`、#1294）。regenerate と同じ
 * `post_meeting_started` / `minutes_written` / `post_meeting_failed` wire を出すため、
 * シェパードペインは既存のイベント処理を流用できる。ファイルはセッションへコピーされる
 * ため CLI 側はプロジェクト外パスも受けるが、この UI 経路はツリー由来なので常に
 * プロジェクト配下になる。`cancel()` はプロセスツリーごと落とす。
 */
export function runIngest(options: RunIngestOptions): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  void selectedBackend(options.repoRoot, options.projectDir).then((backend) => {
    if (killRequested) return null
    recordBackend('shepherd_ingest', backend, true)
    return spawnLlmDoggies({
      repoRoot: options.repoRoot,
      projectDir: options.projectDir,
      backend,
      // filePath はユーザー選択パスなので `--` の後ろに置き、`-` 始まり値の option 誤認を
      // 構造的に断つ（join の URL と同型）。
      args: ['shepherd', 'ingest', '--json', '--dir', options.projectDir, '--', options.filePath],
      onEvent: options.onEvent,
      onClose: options.onClose,
      onError: options.onError,
    })
  })
    .then((h) => {
      if (!h) return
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

/** 議事録のあとに作れる追加の成果物 1 件（#2544）。項目と初期値は CLI が正本で、desktop は持たない。 */
export type PostMeetingExtraStep = { name: string; label: string; defaultChecked: boolean }

/**
 * 追加の成果物の一覧を返す（`shepherd post-meeting-extras --list --json`、#2544）。
 * 名前・表示名・desktop での初期チェックは CLI のステップ宣言から取り、ここでは持たない。
 */
export function listPostMeetingExtras(options: { repoRoot: string }): Promise<PostMeetingExtraStep[]> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      args: ['shepherd', 'post-meeting-extras', '--list', '--json'],
      onEvent: (envelope) => {
        if (envelope.event === 'post_meeting_extras_listed') {
          resolve(
            envelope.payload.steps.map((step: DoggiesPostMeetingExtraStep) => ({
              name: step.name,
              label: step.label,
              defaultChecked: step.default,
            }))
          )
        }
      },
      onClose: () => reject(new Error('doggies shepherd post-meeting-extras --list closed without emitting a result')),
      onError: fail,
    }).catch(fail)
  })
}

export interface RunPostMeetingExtrasOptions
  extends Pick<SpawnDoggiesOptions, 'repoRoot' | 'onEvent' | 'onClose' | 'onError'> {
  /** 対象プロジェクトの絶対パス。 */
  projectDir: string
  /** 議事録を作った録音セッション ID（`post_meeting_started` の `session_ts`）。 */
  sessionTs: string
  /** 議事録のプロジェクト相対パス（`1_Communication/Minutes/*.md`）。 */
  minutesRel: string
  /** 作る項目（`listPostMeetingExtras` の name）。 */
  steps: string[]
  /** 同じ Desktop 会議から直後に起動する場合に、その会議の選択値を使う。 */
  backend?: ShepherdBackend
}

/**
 * 議事録が済んだ会議に、選ばれた追加の成果物だけを作る（`shepherd post-meeting-extras --json`、#2544）。
 * 会議の子プロセスとは別のプロセスで、議事録ができた時点で起動する。図解は LLM を回すので数分かかる。
 */
export function runPostMeetingExtras(options: RunPostMeetingExtrasOptions): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  void selectedBackend(options.repoRoot, options.projectDir, options.backend).then((backend) => {
    if (killRequested) return null
    const secretsRequested = !options.steps.every((step) => step === 'pdf')
    recordBackend('shepherd_post_meeting_extras', backend, secretsRequested)
    const spawn = secretsRequested
      ? (spawnOptions: SpawnDoggiesOptions) => spawnLlmDoggies({ ...spawnOptions, projectDir: options.projectDir, backend })
      : spawnDoggies
    return spawn({
      repoRoot: options.repoRoot,
      // session-ts と議事録パスは CLI が払い出した値。プロジェクトパスは `--` より後ろに置く。
      args: [
        'shepherd',
        'post-meeting-extras',
        ...(secretsRequested ? [] : ['--backend', backend]),
        '--json',
        '--session-ts',
        options.sessionTs,
        '--minutes',
        options.minutesRel,
        ...options.steps.flatMap((step) => ['--step', step]),
        '--',
        options.projectDir,
      ],
      secretCapabilities: [],
      onEvent: options.onEvent,
      onClose: options.onClose,
      onError: options.onError,
    })
  })
    .then((h) => {
      if (!h) return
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
