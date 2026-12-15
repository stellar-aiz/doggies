// doggies CLI を spawn し、stdout の JSONL（#945 の wire 契約）を renderer へ relay する。
//
// 進捗ストリームの IPC/relay は tauri-plugin-shell の JS 側イベント API をそのまま使う
// （#949 意思決定 #1: Channel<T> を自前実装しない）。永続化（RunLog / SQLite）は全て
// Python の doggies runtime 側が担うため、stdout の relay 自体は「受け取ったものを
// そのまま renderer に渡すだけ」に徹する。
//
// 一方、spawn 前の env 解決（keychain からの API キー注入、#951）はこのファイルの
// 責務として持つ——spawnDoggies が全 doggies 起動の唯一の合流点であり、呼び出し元
// （setup.ts/projects.ts）を変更せず一律で恩恵が及ぶ場所がここしか無いため。

import { Command } from '@tauri-apps/plugin-shell'
import { invoke } from '@tauri-apps/api/core'
import { getVersion } from '@tauri-apps/api/app'
import { resolveSecretEnv, type SecretCapability } from './secrets'
import { appendAppLog, recordAppDiagnostic } from './app-log'

// #945 の envelope 対応表（event/level/stage/payload）をそのまま discriminated union に写す。
// #948（shepherd setup）の語彙も同じ wire 契約（{ts,level,stage,event,payload}）を
// 踏襲するため同じ union に加える。`stream_started` は husky/setup 両方が出すが
// payload 形状が異なる（setup 側に `runlog_dir` が無い）ため `runlog_dir` を optional にする。
// husky は #1003 で 7 phase pipeline を廃止し `husky chat`（継続対話の 1 ターン）へ移行。
// `phase_started`/`phase_completed` は producer 消滅により削除、`turn_completed` が
// 次ターンの `--resume` に使う session_id と応答本文を運ぶ。
// list-tree（#1020）が返す再帰ツリーのノード。desktop 右ペインが実データを描画する。
// folder は children（空でも）を持ち、file は持たない。
export type DoggiesTreeNode = {
  name: string
  type: 'folder' | 'file'
  children?: DoggiesTreeNode[]
}

// shepherd list-recordings（#1105）が返す録音セッション 1 件。議事録化できていない録音
// （`minutes_rel === null`）を左レールの「未議事録の記録」で拾うために使う。preview は
// 中央プレビュー用の transcript 先頭抜粋（全文は transcript.txt が正）。audio_file は
// セッション内の音声ファイル名（音声のみの録音 = preview 空でも議事録化できる。#1294）。
// busy は「今その録音を別の処理（listen の会議後処理・CLI 直実行の作り直し）が持っているか」
// （#2893 のロックを一瞬取って確かめる。#2931）。確かめられなければ null と busy_error（理由名。
// 画面には出さず、CLI が stderr に同じ理由を出して applog に残る）。議事録済みの録音は確かめず false。
export type DoggiesRecording = {
  session_ts: string
  transcript_bytes: number
  preview: string
  audio_file: string | null
  minutes_rel: string | null
  busy: boolean | null
  busy_error: string | null
}

// shepherd post-meeting-extras --list（#2544）が返す追加の成果物 1 件。default は desktop での初期チェック。
export type DoggiesPostMeetingExtraStep = {
  name: string
  label: string
  default: boolean
}

// husky list-chats（#1954）が返す過去の会話 1 件。本文は含めない（#173）。started_at は最初の
// 保存ターンの時刻（ターンが無ければ会話記録の更新時刻、壊れた記録では空文字）。題名の無い会話は
// 本文から題名を作らず固定表示にするので、最初の依頼の冒頭は返さない（#174）。
export type DoggiesJournalChat = {
  chat_key: string
  backend?: 'claude' | 'codex' | null
  error?: string | null
  started_at: string
  // title は最初の依頼の表示文から一度だけ確定した会話の題名（#174）。無題の会話は null。
  title: string | null
  // 記録に再開 ID があり、続きを送れるか（#174）。古い CLI は返さない。
  resumable?: boolean
  turn_count: number
}

// husky chat-turns（#173）が返す 1 会話の保存済みターン（古い順）。
// run_id は turn 完了時の RunLog run_id（titles/ と突き合わせる鍵。#1963 で additive に追加）。
export type DoggiesJournalTurn = { run_id: string | null; at: string; prompt: string; reply: string; stopped?: boolean; stop_reason?: string;
  display_prompt?: string; attachments?: { id: string; rel_path: string; name: string; mime: string; bytes: number; missing?: boolean }[] }



/** 1 犬 stage の実効 AI モデル（`doggies models list --json`・#1259）。 */
export type DoggiesModelEntry = {
  dog: string
  stage: string
  backend: string
  model: string | null
  default_model?: string | null
  source: 'frontmatter' | 'user'
}

// --- 同梱 SBOM（CycloneDX 1.6・`doggies deps sbom --json`・#2094）--------------
// 表示用の中間 schema を発明せず、CycloneDX の綴りをそのまま型にする（画面に出す値と
// 情シスへ渡すファイルの正典を 2 つにしない）。導出は lib/sbom.ts の純関数が持つ。

export type DoggiesSbomProperty = { name: string; value: string }

export type DoggiesSbomLicenseEntry = {
  license?: { id?: string; name?: string }
  /** SPDX 式（`MIT OR Apache-2.0` 等）。id と排他。 */
  expression?: string
}

export type DoggiesSbomComponent = {
  type?: string
  name: string
  version?: string
  purl?: string
  /** CycloneDX の scope。`required` / `optional` / `excluded`（= 配布物に載らない）。 */
  scope?: string
  licenses?: DoggiesSbomLicenseEntry[]
  properties?: DoggiesSbomProperty[]
}

export type DoggiesSbomDocument = {
  specVersion?: string
  serialNumber?: string
  metadata?: {
    timestamp?: string
    component?: { name?: string; version?: string; properties?: DoggiesSbomProperty[] }
    properties?: DoggiesSbomProperty[]
  }
  components?: DoggiesSbomComponent[]
}

/** 読み出し結果。読めなかった場合も人が読める `reason` を必ず持つ（空白を出さない）。 */
export type DoggiesSbomRead =
  | { status: 'ok'; source: string; sbom: DoggiesSbomDocument }
  | { status: 'missing' | 'unreadable'; source: string; reason: string }

// --- 同梱の第三者ライセンス告知（`doggies deps notices --json`・#2096）----------
// 本文（Markdown）は配布物に入っている生成物そのままを受け取る。画面側で組み直さない ——
// 表示しているものと、情シスへ渡るファイルが食い違わないようにする。

/** 読み出し結果。`licenseTexts` は同梱されている SPDX id の一覧（本文そのものではない）。 */
export type DoggiesNoticesRead =
  | {
      status: 'ok'
      source: string
      notices: string
      license_texts: string[]
      license_texts_dir: string
    }
  | { status: 'missing' | 'unreadable'; source: string; reason: string }

/** インポートの整理（`project import --restructure`・#1906/#1932）の 1 項目。
 * CLI の `core/schema/restructure_plan.json` と 1:1（適用結果は system 合成値なので別型）。 */
export type RestructureItem = { source: string; destination: string; confidence: number; reason: string }

/** 動かさなかった項目。`cause` はなぜ動かさなかったかを必ず持つ（silent skip を作らない）。 */
export type RestructureUnclassified = RestructureItem & { cause: string }

/** プラン相（`--restructure`）の結果。この時点でファイルは 1 つも動いていない。
 * `plan_path` は CLI が承認相のために永続化したプランの場所。 */
export type RestructurePlan = {
  items: RestructureItem[]
  unclassified: RestructureUnclassified[]
  plan_path: string
}

/** 適用相（`--restructure --only …`）の結果。LLM は回らない。
 * `skipped` の cause は not_selected / missing / collision / error（error のみ message を伴う）。 */
export type RestructureReport = {
  moved: (RestructureItem & { moved_to: string })[]
  skipped: (RestructureItem & { cause: string; message?: string })[]
  unclassified: RestructureUnclassified[]
}

/** 同じセッションの会議後処理が既に走っていて断ったときの内訳（#2893）。無ければ通常の失敗。 */
export type SessionRefusal = {
  reason?: 'session_busy' | 'session_lock_unavailable'
  cause?: string
}

/** 共有メモリの 1 操作の結果（`services/project_memory.py` の operate。#3079）。本文は read のときだけ載る。 */
export type ProjectMemoryResult = {
  ok: boolean
  reason?: string
  version?: string
  text?: string
  entries?: { path: string; description: string; updated_at: string }[]
  next_cursor?: string | null
}

/** `doggies org list --json` の 1 所属（#3166）。name は利用者が付けた表示名だけ（無ければ null）。 */
export type DoggiesOrg = {
  org_id: string
  name: string | null
  is_default: boolean
  project_count: number
}

/** 名簿の 1 束（members か partners/<名前>）と、その中の人・今回の選択（#3621）。error は読めない束の理由。 */
export type RosterBundle = {
  unit: string
  kind: 'members' | 'partners'
  name: string
  description: string
  /** 束から 1 人でも選んでいるか（人を持たない束は、束そのものを選んでいるか）。 */
  selected: boolean
  /** 選んだ人数と全員の人数（人を持たない束は 1 つ中の 0 か 1）。 */
  selected_count: number
  total: number
  /** key は `--only` にそのまま渡す値。人を持たない束は unit をそのまま渡す。 */
  people: { name: string; key: string; selected: boolean }[]
  error?: string
}

/** `doggies roster import --json` の結果（#3621）。失敗も同じ形で、result が failed になり reason が付く。 */
/** activation key file 1 つを確かめた結果（Core の `services/activation.check_bytes`）。 */
export type ActivationCheck = {
  result: string
  company?: string | null
  effective_from?: string | null
  expires_at?: string | null
  contracted_max_accounts?: number | null
  accounts_count?: number | null
}

/** `doggies activation status` / `import` の結果。`account` は Core が照合に使う値そのもの。 */
export type ActivationStatus = {
  allowed: boolean
  account: { os: string; machine: string; name: string; domain?: string }
  store: string
  checked_at: string
  files: (ActivationCheck & { file: string })[]
  imported?: ActivationCheck & { stored: 'copied' | 'existing' | 'refused'; file: string | null }
}

export type RosterImport = {
  project: string
  roster_dir: string
  team_file: string
  /** 書く前に今の team.md と比べた結果。失敗が早いと付かない。 */
  state?: 'absent' | 'same' | 'differs'
  result: 'created' | 'unchanged' | 'replaced' | 'not_replaced' | 'dry_run' | 'failed'
  reason?: string
  bytes?: number
  bundles?: RosterBundle[]
  /** 前回選んだのに名簿に見つからない束（name が null）と人。 */
  missing?: { unit: string; name: string | null }[]
}

/** PC 音声の収音が録っている対象（#45）。process はすべてのアプリ、device は再生先 1 台（name は機器名）。 */
export type AudioCaptureTarget = { mode: 'process' | 'device'; name: string | null }

/** チャットの取り込みの結果（connector 1 つ分、#164）。connector が null なのは、取り込める物が 1 つも無いとき。 */
export type ChatMinutesFetch =
  | { connector: string; ok: true; threads: number; messages: number; restarted: string | null }
  | { connector: string | null; ok: false; detail_code: string; message: string }

/** チャットの議事録 1 日分の結果（#164）。path は project 相対。message は失敗のときだけ付く。 */
export type ChatMinutesDay = {
  date: string
  outcome: 'created' | 'rebuilt' | 'skipped' | 'failed'
  reason: string | null
  path: string | null
  message?: string
}

export type DoggiesEnvelope =
  | { event: 'conversation_deleted'; ts: string; level: 'info'; stage: null; payload: { chat_key: string } }
  | {
      event: 'stream_started'
      ts: string
      level: 'info'
      stage: null
      payload: { doggies_version: string; protocol_version: number; runlog_dir?: string }
    }
  | {
      event: 'session_started'
      ts: string
      level: 'info'
      stage: null
      // shepherd correct（edit_turn）の会話の開始。Husky・Doberman の会話は chat_started（#3461、desktop は Rust が読む）。
      payload: {
        project_dir: string
        resume_session_id?: string | null
      }
    }
  | {
      // セッションタイトル（#1963）。継続対話 verb（shepherd correct）が
      // 会話の初回ターンで session_started の直後に 1 回だけ流す。生成に失敗したターンでは流れない。
      event: 'session_titled'
      ts: string
      level: 'info'
      stage: null
      payload: { run_id: string; title: string }
    }
  | {
      // ターン実行中の tool 呼び出し（#1036）。重いターン（数分）の liveness を UI に伝える。
      // payload は {tool, input_hint}・stage null。
      event: 'tool_activity'
      ts: string
      level: 'info'
      stage: string | null
      payload: { tool: string | null; input_hint?: string | null }
    }
  | {
      // minutes_changed / minutes_path は shepherd correct（v2、#1382）のみが載せる。
      // true=対象議事録が書き換わった / false=変わらなかった / null=判定不能（読み取り失敗）。
      // 応答本文の言い分ではなく Python 側が撮った FS 差分なので、UI はこれだけを信じてよい。
      // minutes_path は「ターン終了時点」の対象パス。リネーム（#1463）が起きたターンでは
      // 呼び出し時に渡した値と異なる新しいパスが返るので、消費側は差分を見て追随する。
      event: 'turn_completed'
      ts: string
      level: 'info'
      stage: string | null
      payload: {
        session_id: string
        text: string
        model?: string
        minutes_path?: string
        minutes_changed?: boolean | null
        history_persisted?: boolean
        continuation_ready?: boolean
      }
    }
  // doberman overview（整備欄の読み取り。資料を数えず LLM も使わない、#237）。表示のための sniff は起動しない。
  | { event: 'overview_completed'; ts: string; level: 'info'; stage: null; payload: import('./doberman').DobermanOverview }
  // doberman patrol --due・--all・--stopped（#3489）: 時期の判定・自動整備の終わり（未了なら level は error）・利用者の停止の記録。
  | { event: 'context_proposal_started'; ts: string; level: 'info'; stage: null; payload: import("./doberman").DobermanProposalStart }
  // doberman context-proposal --dismiss（Issue #120）: 整備カードの「提案を見送る」の結果。
  | { event: 'context_proposal_dismissed'; ts: string; level: 'info'; stage: null; payload: import("./doberman").DobermanProposalDismiss }
  // last は台帳の直近の一括整備の記録で、patrol_all_completed の本体と同じ形（台帳が無ければ null、#233）。
  | { event: 'patrol_due'; ts: string; level: 'info'; stage: null; payload: { due: boolean; reason: string; check_id?: string; last?: import('./doberman').DobermanPatrolRun | null; proposal?: import('./doberman').DobermanProposalStart } }
  | { event: 'patrol_all_completed'; ts: string; level: 'info' | 'error'; stage: null; payload: import('./doberman').DobermanPatrolAllPayload }
  | { event: 'patrol_stopped'; ts: string; level: 'info'; stage: null; payload: { recorded: boolean } }
  | { event: 'orgs_listed'; ts: string; level: 'info'; stage: null; payload: { orgs: DoggiesOrg[] } }
  | { event: 'roster_imported'; ts: string; level: 'info'; stage: null; payload: RosterImport }
  | { event: 'activation_status'; ts: string; level: 'info'; stage: null; payload: ActivationStatus }
  | {
      // `doggies tool memory --origin desktop` の結果（#3079）。失敗も ok=false の同じ event で返る。
      event: 'memory_result'
      ts: string
      level: 'info'
      stage: null
      payload: ProjectMemoryResult
    }
  | {
      // doberman groom --progress の途中経過（#3607）。走査の単位 1 つ分の候補で、プランはまだ保存されていない。
      event: 'groom_scanned'
      ts: string
      level: 'info'
      stage: null
      payload: import('./doberman').DobermanGroomScanned
    }
  | {
      // doberman groom のプラン作成（LLM 不使用、#3203）。何も消していない。
      event: 'groom_planned'
      ts: string
      level: 'info'
      stage: null
      payload: import('./doberman').DobermanGroomPlan
    }
  | {
      // doberman groom --only の適用結果（#3203）。選んだものが 1 件でも消えなければ level は error・終了コードは 1（#3256）。
      event: 'groom_applied'
      ts: string
      level: 'info' | 'error'
      stage: null
      payload: import('./doberman').DobermanGroomReport
    }
  | {
      // doberman maintenance-init の結果（LLM 不使用、#9）。lock_busy・io_error・unsafe_entry があれば level は error・終了コードは 1。
      event: 'maintenance_initialized'
      ts: string
      level: 'info' | 'error'
      stage: null
      payload: import('./doberman').DobermanMaintenanceInitReport
    }
  | {
      event: 'turns_listed'
      ts: string
      level: 'info'
      stage: null
      payload: import('./doberman').DobermanHistory
    }
  | {
      // doberman chat-turns（#183）の静的結果。会話を選んだときだけ読む 1 会話の本文。
      event: 'saved_turns_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { chat_key: string; turns: import('./doberman').DobermanSavedTurn[]; complete: boolean }
    }
  | {
      event: 'session_ended'
      ts: string
      level: 'info' | 'error'
      stage: null
      // reason は `completed`（完了）か `interrupted`（shepherd listen の Ctrl-C 終了）。
      payload: {
        reason: 'completed' | 'interrupted'
      }
    }
  // --- shepherd listen/join の会議ライブ語彙（#1045、PROTOCOL_VERSION 1） ---
  | {
      event: 'chat_message' | 'chat_reply'
      ts: string
      level: 'info'
      stage: null
      payload: { text: string }
    }
  | {
      event: 'chat_available'
      ts: string
      level: 'info'
      stage: null
      payload: { available: boolean; reason: string }
    }
  | {
      event: 'listen_started'
      ts: string
      level: 'info'
      stage: null
      payload: { project_name: string; session_ts: string }
    }
  | {
      event: 'transcript_appended'
      ts: string
      level: 'info'
      stage: null
      payload: { source: 'onsite' | 'remote'; text: string }
    }
  | {
      // thinking = バックヤードチャットの LLM が考え中（会議中の助言の standby は #3185 で無くなった）
      event: 'status_changed'
      ts: string
      level: 'info'
      stage: null
      payload: { state: 'thinking' }
    }
  | {
      event: 'pre_meeting_loaded'
      ts: string
      level: 'info' | 'warning'
      stage: null
      payload: {
        loaded: boolean
        root_question?: string
        day_one_hypothesis?: string[]
        recent_decisions?: string[]
        suggested_agenda?: string[]
      }
    }
  | { event: 'audio_capture_started'; ts: string; level: 'info'; stage: null; payload: { source: string } }
  | { event: 'audio_input_status'; ts: string; level: 'info'; stage: null; payload: { source: string; state: 'active' | 'silent' | 'failed' } }
  // #2570（PROTOCOL_VERSION 6）: listen の音源 1 つが取れなくなった。録音は残りの音源で続く。
  | { event: 'audio_capture_failed'; ts: string; level: 'error'; stage: null; payload: { source: string; reason: string; at_startup: boolean } }
  // #45（PROTOCOL_VERSION 8）: PC 音声で録っている対象（すべてのアプリ／再生先 1 台）と、
  // マイクに音があるのに PC 音声が届かないときの案内。
  | { event: 'audio_capture_target'; ts: string; level: 'info'; stage: null; payload: AudioCaptureTarget & { source: string } }
  | { event: 'remote_audio_missing'; ts: string; level: 'warning'; stage: null; payload: AudioCaptureTarget & { source: string; silent_for_s: number } }
  | { event: 'spine_failed'; ts: string; level: 'warning'; stage: null; payload: { spine: string; error: string } }
  | { event: 'bot_joined'; ts: string; level: 'info'; stage: null; payload: { provider: string } }
  // session_ts は議事録のあとに post-meeting-extras を起動するときの鍵（#2544）。
  | { event: 'post_meeting_started'; ts: string; level: 'info'; stage: null; payload: { steps: string[]; session_ts?: string } }
  // 文字起こし中は区間ごとに進み具合が付く（#2954）。段階が変わったときは step だけ。
  | { event: 'post_meeting_progress'; ts: string; level: 'info'; stage: null; payload: { step: 'recording' | 'transcription' | 'minutes' | 'done' } & Partial<PostMeetingTranscriptionProgress> }
  | { event: 'post_meeting_step_started'; ts: string; level: 'info'; stage: null; payload: { step: string } }
  // 成果物ステップ（pdf #2042 / slack #2072）の soft-fail。議事録自体は書けているので run は
  // 失敗扱いにしない。desktop は minutes_written による完了表示と独立に warn として積む（#2204）。
  | {
      event: 'post_meeting_step_failed'
      ts: string
      level: 'warn'
      stage: null
      payload: { step: string; error: string }
    }
  // 議事録のあとに作る追加の成果物（#2544）。listed は `post-meeting-extras --list` の 1 envelope、
  // skipped は作る前に止めた理由、finished は各項目の結果。
  | {
      event: 'post_meeting_extras_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { steps: DoggiesPostMeetingExtraStep[] }
    }
  | {
      event: 'post_meeting_extras_skipped'
      ts: string
      level: 'warn'
      stage: null
      payload: { reason: string; message: string }
    }
  | {
      event: 'post_meeting_extras_finished'
      ts: string
      level: 'info'
      stage: null
      payload: { results: Record<string, 'written' | 'failed'> }
    }
  | {
      event: 'minutes_written'
      ts: string
      level: 'info'
      stage: null
      payload: { minutes_path: string | null; text: string }
    }
  // reason / cause は同じセッションの会議後処理が既に走っていて断ったとき（#2893、PROTOCOL_VERSION 7）。
  | { event: 'post_meeting_failed'; ts: string; level: 'error'; stage: null; payload: { error: string } & SessionRefusal }
  // shepherd chat-minutes --fetch --json（#164）。取り込みは connector ごとに 1 行、続けて作る日の一覧、日ごとの
  // 結果、終わり。chat_minutes_finished は議事録を作る側だけの結果で、取り込みの失敗は chat_minutes_fetched に出る。
  | { event: 'chat_minutes_fetched'; ts: string; level: 'info' | 'error'; stage: null; payload: ChatMinutesFetch }
  | { event: 'chat_minutes_started'; ts: string; level: 'info'; stage: null; payload: { pending: string[]; skipped_runs: number } }
  | { event: 'chat_minutes_day'; ts: string; level: 'info'; stage: null; payload: ChatMinutesDay }
  | {
      event: 'chat_minutes_finished'
      ts: string
      level: 'info'
      stage: null
      payload: { status: 'completed' | 'nothing_new' | 'failed'; reason: string | null }
    }
  // チャットのメンション（#177）。react watch --json は状態の変化・受け取り・答え始め・下書きの結果・終わり。本文は出さない
  // ので、一覧は react list --json（listed）で読み直す。replied は react reply --json。
  | { event: 'react_status'; ts: string; level: 'info'; stage: null; payload: import('./react-mentions').ReactStatus }
  | { event: 'react_received'; ts: string; level: 'info'; stage: null; payload: { connector: string; received: number } }
  | { event: 'react_answering'; ts: string; level: 'info'; stage: null; payload: { id: string; dog: string } }
  | {
      event: 'react_drafted'
      ts: string
      level: 'info'
      stage: null
      payload: { id: string; connector: string; dog: string | null; status: 'draft' | 'failed'; reason: string | null }
    }
  | { event: 'react_stopped'; ts: string; level: 'info'; stage: null; payload: { rounds: number } }
  | { event: 'react_mode'; ts: string; level: 'info'; stage: null; payload: { instant: boolean } }
  | {
      event: 'react_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { mentions: import('./react-mentions').Mention[]; errors: { connector: string; detail_code: string; message: string }[] }
    }
  | { event: 'react_replied'; ts: string; level: 'info'; stage: null; payload: { id: string } & import('./react-mentions').MentionReply }
  // ingest --scan --dry-run の候補 1 件（#1553）。path は project 相対・NFC 正規化済みで、
  // 選択後に --only へそのまま渡し返せる表現。
  | {
      event: 'ingest_candidate'
      ts: string
      level: 'info'
      stage: null
      payload: { path: string; size_bytes: number }
    }
  | { event: 'info'; ts: string; level: 'info'; stage: null; payload: { message: string } }
  | { event: 'warning'; ts: string; level: 'warning'; stage: null; payload: { message: string } }
  | {
      event: 'error'
      ts: string
      level: 'error'
      stage: null
      payload: { message: string } & SessionRefusal
    }
  | {
      // 静かな欠損の予告（wire v8・#1402）。ラン開始直後に1回。「実行はできるが、この成果物の
      // この部分だけが空になる」と開始前に分かっている劣化を伝える。ランは止まらないので、desktop は
      // 会話バブルに残して後から読み返せるようにする（statusLine は次の活動で流れてしまう）。
      // payload.key は原因の設定 key で、値そのものは載らない。
      event: 'preflight_warning'
      ts: string
      level: 'warning'
      stage: string | null
      // step はステップ列を持つ verb だけが載せる。title（見出し）は husky の予告だけが載せる（#3097）。
      payload: { key: string; step?: string; skill: string; title?: string; impact: string; remedy: string }
    }
  | { event: 'asset_queued'; ts: string; level: 'info'; stage: null; payload: { asset: string } }
  | { event: 'asset_download_started'; ts: string; level: 'info'; stage: null; payload: { asset: string } }
  | { event: 'asset_download_completed'; ts: string; level: 'info'; stage: null; payload: { asset: string } }
  | {
      event: 'asset_download_failed'
      ts: string
      level: 'error'
      stage: null
      payload: { asset: string; error: string }
    }
  | {
      event: 'setup_completed'
      ts: string
      level: 'info'
      stage: null
      payload: { succeeded: string[]; failed: string[] }
    }
  | {
      event: 'projects_listed'
      ts: string
      level: 'info'
      stage: null
      // org_id は registry で明示設定された project のみ持つ（既定は未設定・#1216/#1224）。
      // desktop はこれを見て「このプロジェクトの org 層メンバーマスタ」を編集する。
      // org_name は利用者が付けた所属の表示名で、無ければ null（#3148。古い CLI では欠ける）。missing は path がディスクに無い stale エントリに CLI が実行時付与するフラグ（#1315）。
      payload: {
        projects: { name: string; path: string; org_id?: string; org_name?: string | null; favorite?: boolean; missing?: boolean }[]
      }
    }
  | {
      // `project import --restructure`（プラン相）が projects_listed の**前**に流す整理案（#1906/#1932）。
      event: 'restructure_planned'
      ts: string
      level: 'info'
      stage: null
      payload: RestructurePlan
    }
  | {
      // `project import --restructure --only …`（適用相）の結果（#1906/#1932）。
      event: 'restructure_applied'
      ts: string
      level: 'info'
      stage: null
      payload: RestructureReport
    }
  | {
      // `settings get` / `project settings get` の静的結果。value は未設定なら null。
      event: 'settings_value'
      ts: string
      level: 'info'
      stage: null
      // in_use は whisper.model だけが添える（会議の言語ごとに、この PC の会議後の文字起こしでいま使われる手段。#3172）。
      payload: {
        key: string
        value: string | null
        in_use?: { language: string; recognizer: string | null; model_name: string | null }[]
        default_on_minutes?: number
        max_minutes?: number
      }
    }
  | {
      // `settings set` / `project settings set` の書き込み完了（#1343 / #2037）。
      // layer は実際に書いた層（`--layer` 省略時は key の default_layer へルーティングされた
      // 結果）。project 層フィールドの GUI 編集はこれを resolve マーカーとして使う。
      event: 'settings_saved'
      ts: string
      level: 'info'
      stage: null
      payload: { key: string; value: string; layer: string; path: string }
    }
  | {
      // `project settings list --json`（#1233）。secret は伏せ字。legacy_sources は旧キーから読んだ項目の由来、
      // missing_connectors は旧設定を引き継ぐ connector が未導入のときの導入コマンド（#2495 / #2611）。
      event: 'settings_listed'
      ts: string
      level: 'info'
      stage: null
      payload: {
        settings: Record<string, string | null>
        legacy_sources?: Record<string, string>
        missing_connectors?: { provider: string; keys: string[]; install: string }[]
      }
    }
  | {
      // `doggies connector list --json`（#2495）。各要素の解釈は lib/connectors.ts が持つ。
      event: 'connectors_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { root: string; root_exists: boolean; connectors: unknown[] }
    }
  | {
      event: 'models_available'
      ts: string
      level: 'info'
      stage: null
      payload: { backend: string; models: string[] }
    }
  | {
      event: 'models_listed'
      ts: string
      level: 'info'
      stage: null
      // 各犬 stage の実効 AI モデル（#1259）。source は frontmatter / settings / default。
      payload: { models: DoggiesModelEntry[] }
    }
  | {
      // `doggies plugin list --json`（#2311）。import せず plugin の宣言（.doggies-plugin/manifest.json）だけを読んだ結果。
      // plugins の各要素の解釈は lib/plugins.ts が持つ（未知の field は無視する作り）。
      event: 'plugins_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { root: string; root_exists: boolean; plugins: unknown[] }
    }
  | {
      // 同梱 SBOM（CycloneDX 1.6）の読み出し結果（#2094）。読めなかった場合も
      // status（missing / unreadable）と人が読める reason を必ず伴う。`sbom` は
      // CycloneDX 文書そのままで、型は lib/sbom.ts が持つ（ここでは unknown）。
      event: 'sbom_read'
      ts: string
      level: 'info' | 'warning'
      stage: null
      payload: DoggiesSbomRead
    }
  | {
      // 同梱の第三者ライセンス告知の読み出し結果（#2096）。sbom_read と同じ約束で、
      // 読めなかった場合も status と人が読める reason を必ず伴う。
      event: 'notices_read'
      ts: string
      level: 'info' | 'warning'
      stage: null
      payload: DoggiesNoticesRead
    }
  | {
      event: 'tree_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { tree: DoggiesTreeNode[] }
    }
  | {
      event: 'recordings_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { recordings: DoggiesRecording[] }
    }
  | {
      // husky list-chats（#1954）の静的結果。過去の会話を開始の古い順で返す（本文は含めない。#173）
      // （プロジェクトを開いた時にスレッド一覧へ復元する材料）。
      event: 'chats_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { chats: DoggiesJournalChat[] }
    }
  | {
      // husky chat-turns（#173）の静的結果。会話を選んだときだけ読む 1 会話の本文。
      event: 'chat_turns_listed'
      ts: string
      level: 'info'
      stage: null
      payload: { chat_key: string; turns: DoggiesJournalTurn[] }
    }
  | {
      event: 'chat_deleted'
      ts: string
      level: 'info'
      stage: null
      payload: { chat_key: string }
    }
  | {
      // `doggies project bind list --json`（#2442）。project 設定の plugins.*.bind の判定
      // （opened / pending / refused / warnings）。各 field の解釈は lib/binds.ts が持つ。
      event: 'binds_listed'
      ts: string
      level: 'info'
      stage: null
      payload: {
        project_dir: string
        version: number
        opened: string[]
        pending: string[]
        pending_resolved: string[]
        refused: { path: string; reason: string }[]
        warnings: string[]
      }
    }
  | {
      // `doggies project bind approve / revoke`（#2442）。承認は bind_approved、取り消しは
      // bind_revoked、縛りで拒まれた・取りやめは bind_refused（reason）。
      event: 'bind_approved' | 'bind_revoked'
      ts: string
      level: 'info'
      stage: null
      payload: { project_dir: string; path: string; warnings?: string[] }
    }
  | {
      event: 'bind_refused'
      ts: string
      level: 'warning'
      stage: null
      payload: { project_dir: string; path: string; reason: string }
    }

/**
 * spawn 済み doggies プロセスの停止ハンドル（#1005）。dog 非依存の共有 primitive
 * として全ての spawnDoggies 呼び出し元（husky chat / shepherd setup / list-projects）
 * に渡る。実バックエンドを叩く犬（今は husky chat のみ）はこの `kill` を停止ボタンに
 * 配線するだけでよく、犬固有ファイルに kill ロジックを持たない。
 */
export interface DoggiesHandle {
  /**
   * doggies プロセスツリー（doggies 自身 + spawn した `claude` CLI 孫プロセス）を
   * まとめて強制終了する。Rust 側 `kill_process_tree` に pid を渡し、孫まで確実に
   * 落として孤児化を防ぐ（plugin-shell の `Child.kill()` は単一 pid にしか届かない
   * ため使わない）。
   */
  kill: () => Promise<void>
  /**
   * SIGTERM による graceful 停止要求（#1045）。shepherd listen/join は SIGTERM を
   * 受けると会議を畳んで post-meeting（議事録生成）まで走ってから自然終了する。
   * 猶予内に落ちない場合の強制終了は `kill` へエスカレーションする（呼び出し元の責務）。
   */
  terminate: () => Promise<void>
  /**
   * 子の標準入力へ JSON の 1 行を書く（末尾の改行はここで足す）。標準入力を開いたまま指示を送る、長く動く子のため
   * （`react watch` のモードの切り替えと停止。#177）。`stdinLine` と同じく、改行を含む値は書かずに reject する。
   * 同じ子への書き込みは呼んだ順に 1 つずつ行う（前の 1 行を書き終えてから次を書く。前が失敗しても次は書く）。
   */
  writeLine: (line: string) => Promise<void>
}

export interface SpawnDoggiesOptions {
  /** doggies リポジトリのルート（`uv run --project` に渡す）。 */
  repoRoot: string
  /** `doggies` の後ろに続く引数（例: `['husky', 'take', dir, '--seq', '1', '--json']`）。 */
  args: string[]
  /** 改行なしの JSON 1 行。本文を argv / applog に載せず子へ渡す。 */
  stdinLine?: string
  /** 標準入力の項目数を、内容を含めず起動診断に残すときに指定する。 */
  stdinItemCount?: number
  /**
   * 子の作業ディレクトリ（絶対パス）。cwd が project であることを要求する verb（`doggies tool <plugin>:<name>`。
   * #2441 意思決定 1）に使う。dev 実行では相対の repoRoot を先に絶対パスへ直す（cwd を移しても同じ repo を指す）。
   */
  cwd?: string
  /** 子が必要とする資格情報。不要なら空配列を明示する。args から推測しない（#2181）。 */
  secretCapabilities: readonly SecretCapability[]
  onEvent: (envelope: DoggiesEnvelope) => void
  /** JSON として parse できなかった行（wire 契約外の出力）。 */
  onUnparseableLine?: (line: string) => void
  /** stderr の 1 行（applog へは従来どおり残る）。失敗表示に手掛かりを添える呼び手だけが使う（#1656）。 */
  onStderrLine?: (line: string) => void
  /** Correlation only; never contains user input. */
  diagnosticId?: string
  diagnosticSession?: string | null
  onClose?: (result: { code: number | null; signal: number | null }) => void
  onError?: (error: unknown) => void
}

/** dev 実行の相対な repoRoot（既定 `../..`）を、アプリの cwd 基準で絶対パスにする（`cwd` を移す spawn 専用）。 */
async function absoluteRepoRoot(repoRoot: string): Promise<string> {
  const { resolve } = await import('@tauri-apps/api/path')
  return resolve(repoRoot)
}

/**
 * アプリログ 1 行の先頭に付ける verb 名（例: `husky chat`）を argv から作る（#1763）。
 *
 * 先頭の連続する非フラグトークンだけを採る。フラグ値（`--prompt` に続くユーザーの
 * 依頼文や `--` の後ろのプロジェクトパス）をログへ載せないための境界であって、
 * 見栄えの都合ではない。
 */
function describeInvocation(args: string[]): string {
  const verb: string[] = []
  for (const arg of args) {
    if (arg.startsWith('-')) break
    verb.push(arg)
  }
  return verb.join(' ') || 'doggies'
}

/**
 * 改行区切りの JSONL を、chunk 単位で届いても行単位で届いても正しく分解する
 * ための最小限のバッファ。stdout の配信粒度が未確定（#949 意思決定 #1 の留保）
 * なため、どちらの場合でも壊れないようにする。
 */
class LineBuffer {
  private pending = ''

  push(chunk: string, onLine: (line: string) => void): void {
    // 改行を含まない chunk は素の連結だけで済ませる。改行が無ければ split しても
    // 何も取り出せないため、改行なし chunk が連続すると pending 全体を毎回
    // 無駄に再スキャンすることになる（大きい payload が細切れで届く場合に効く）。
    if (!chunk.includes('\n')) {
      this.pending += chunk
      return
    }
    this.pending += chunk
    const lines = this.pending.split('\n')
    this.pending = lines.pop() ?? ''
    for (const line of lines) {
      if (line.length > 0) onLine(line)
    }
  }

  flush(onLine: (line: string) => void): void {
    if (this.pending.length > 0) onLine(this.pending)
    this.pending = ''
  }
}

// UAT / 自動テスト用の fixture HOME 注入（#1225）。scripts/env-provision が worktree ごとに
// 冪等生成する fixture HOME（`~/.doggies/config/projects.json` 相当、ダミープロジェクト
// 登録済み）を Vite env（Makefile の `desktop-dev` が注入）経由で受け取り、doggies CLI
// 子プロセスの env に HOME と USERPROFILE を差し込む。desktop プロセス自体や npm/cargo 等のビルド
// ツールチェインの HOME は変えない（asdf/nvm/rustup 等のバージョンマネージャが実 HOME に
// 依存しており、プロセス全体で差し替えると壊れるため）。未設定時は no-op（配布ビルドでは
// 常に未設定）。
export async function resolveFixtureHomeEnv(): Promise<Record<string, string>> {
  const fixtureHome = import.meta.env.VITE_DOGGIES_FIXTURE_HOME
  return fixtureHome ? invoke('resolve_fixture_home_env', { fixtureHome }) : {}
}

/**
 * 同梱 doggies core を起動するための shell scope 名（#1657）。
 *
 * 実体パスは capabilities（`doggies-core-{unix,windows}.json`）が
 * `$RESOURCE/doggies-core/doggies` として宣言し、tauri-plugin-shell が `$RESOURCE` を
 * 展開する。JS はこの名前しか知らない（パス解決も OS 分岐もここには無い）。
 */
export const BUNDLED_CORE_COMMAND = 'doggies-core'

/** 会議後の文字起こしの進み具合（#2954）。`eta_s` は直近の速さからの目安で、止まったかの判断には使わない。 */
export type PostMeetingTranscriptionProgress = {
  done: number
  total: number
  audio_position_s: number
  audio_total_s: number
  seconds_per_audio_second: number | null
  eta_s: number | null
}

/**
 * doggies CLI を spawn し、stdout の JSONL を行ごとにパースして `onEvent` に渡す。
 *
 * dev（`npm run dev`/`tauri dev`）は `uv run --project {repoRoot} doggies ...` で
 * ソースツリーを直接実行する。配布ビルド（`import.meta.env.DEV === false`）では
 * エンドユーザー環境に `uv`/Python ソースツリーが無いため、代わりに同梱した
 * doggies core（`resources` として組み込んだ PyInstaller onedir ツリー、#947/#953/#1657）を
 * 直接起動する。`repoRoot` は dev 専用で、同梱起動では使わない（自己完結のため）。
 *
 * **`Command.sidecar` ではなく `Command.create` を使うのは onedir 化の帰結である（#1657）。**
 * Tauri の `externalBin`（sidecar）は単一ファイル前提でディレクトリツリーを載せられない。
 * 実体は capabilities（`doggies-core-{unix,windows}.json`）の scope が
 * `$RESOURCE/doggies-core/doggies` として宣言し、tauri-plugin-shell が `$RESOURCE` を
 * 展開する。したがって JS が知るのは scope 名だけでよく、ここでパス解決はしない。
 */
export async function spawnDoggies(options: SpawnDoggiesOptions): Promise<DoggiesHandle> {
  const { repoRoot, args, onEvent, onUnparseableLine, onClose, onError } = options
  const invocation = describeInvocation(args)
  const observed = args[0] === 'shepherd' && ['listen', 'join', 'stop', 'regenerate-minutes'].includes(args[1])
  const childId = options.diagnosticId ?? crypto.randomUUID()
  let childPid: number | undefined = undefined
  const commandArgs = import.meta.env.DEV ? ['run', '--project', options.cwd ? await absoluteRepoRoot(repoRoot) : repoRoot, 'doggies', ...args] : args
  const inputDiagnostic = options.stdinItemCount === undefined ? undefined : {
    selected_count: options.stdinItemCount,
    argv_chars: commandArgs.join(' ').length,
  }
  const diagnose = (
    event: 'child_spawn' | 'child_close' | 'child_error' | 'child_kill' | 'child_terminate',
    result: { code?: number | null; signal?: number | null; failure_stage?: 'spawn' | 'stdin_write'; os_error?: number } = {},
  ) => {
    if (observed || inputDiagnostic) recordAppDiagnostic({
      event, operation: invocation.replace(' ', '_'), child_id: childId, child_pid: childPid,
      session: options.diagnosticSession, ...inputDiagnostic, ...result,
    })
  }
  const diagnoseInputFailure = (failure_stage: 'spawn' | 'stdin_write', error: unknown) => {
    // plugin-shell は Rust の OS エラーを文字列で返す。ログには数値だけを残す。
    const code = /\(os error (\d+)\)/.exec(String(error))?.[1]
    diagnose('child_error', inputDiagnostic ? { failure_stage, os_error: code ? Number(code) : undefined } : {})
  }
  const capabilities = options.secretCapabilities
  const secretEnv = capabilities.length > 0
    ? await resolveSecretEnv(capabilities, invocation).catch((error: unknown) => {
      if (args[0] === 'shepherd') {
        recordAppDiagnostic({ event: 'child_error', operation: invocation.replace(' ', '_'), child_id: childId, error_kind: 'credential' })
      }
      throw error
    })
    : {}
  const env = {
    ...secretEnv,
    ...await resolveFixtureHomeEnv(),
    // 子の RunLog と applog の child_id を突き合わせる鍵（#2954）。会議後の処理が desktop より
    // 長く生きたかを doctor が答える。秘密ではないので、どの子にも同じ規則で渡す。
    DOGGIES_DESKTOP_CHILD_ID: childId,
  }
  const spawnOptions = {
    ...(Object.keys(env).length ? { env } : {}),
    ...(options.cwd ? { cwd: options.cwd } : {}),
  }
  // シェル文字列を組んで `sh -c` へ渡さない（org_root 等ユーザー選択パスを
  // そのまま argv 要素として渡すことでシェルメタ文字の解釈自体を発生させない）。
  const command = import.meta.env.DEV
    ? Command.create('exec-doggies', commandArgs, spawnOptions)
    : Command.create(BUNDLED_CORE_COMMAND, commandArgs, spawnOptions)

  const buffer = new LineBuffer()
  const handleLine = (line: string): void => {
    try {
      onEvent(JSON.parse(line) as DoggiesEnvelope)
    } catch {
      onUnparseableLine?.(line)
    }
  }

  // stderr は UI に出さないが、**捨てずにアプリログへ残す**（#1763）。ここには
  // `--json` 実行時に退避された人間向け出力（#945）と、click が出す `Error: ...` が
  // 流れる。confined 再実行より前に落ちるとプロジェクト内の RunLog は 1 行も書かれない
  // ため、「アプリログを開く」ボタンで開発者が受け取れる唯一の手掛かりがこれになる。
  // 1 行 = 1 IPC にすると、Rich の進捗出力のように行数の多い verb で
  // invoke + ログのファイル書き込みが行数ぶん往復する。行の帰属（prefix）は保ったまま、
  // **chunk 単位でまとめて 1 回**送る。行は 1 つも落とさない。
  const stderrBuffer = new LineBuffer()
  const logStderr = (drain: (onLine: (line: string) => void) => void): void => {
    const lines: string[] = []
    drain((line) => {
      lines.push(`[${invocation}] ${line}`)
      options.onStderrLine?.(line)
    })
    if (lines.length === 0) return
    // 診断のための配管であって機能ではないので、書き込み失敗でランを落とさない。
    void appendAppLog(lines.join('\n')).catch(() => {})
  }

  command.stdout.on('data', (chunk) => buffer.push(chunk, handleLine))
  command.stderr.on('data', (chunk) => logStderr((onLine) => stderrBuffer.push(chunk, onLine)))
  command.on('close', (data) => {
    buffer.flush(handleLine)
    logStderr((onLine) => stderrBuffer.flush(onLine))
    diagnose('child_close', { code: data?.code ?? null, signal: data?.signal ?? null })
    onClose?.(data)
  })
  command.on('error', (error) => { diagnose('child_error'); onError?.(error) })

  if (options.stdinLine?.includes('\n')) throw new Error('stdinLine must be a single JSON line')
  const child = await command.spawn().catch((error: unknown) => { diagnoseInputFailure('spawn', error); throw error })
  childPid = child.pid
  diagnose('child_spawn')
  if (options.stdinLine !== undefined) {
    try {
      await child.write(options.stdinLine + '\n')
    } catch (error) {
      if (inputDiagnostic) diagnoseInputFailure('stdin_write', error)
      await invoke('kill_process_tree', { pid: child.pid })
      throw error
    }
  }
  // 停止（#1005）は Rust 側 kill_process_tree に pid を渡してプロセスツリーごと
  // 落とす。plugin-shell の child.kill() は単一 pid にしか SIGKILL を送らず孫の
  // claude CLI が孤児化するため使わない（capabilities に shell:allow-kill も足さない）。
  let writing: Promise<unknown> = Promise.resolve()
  return {
    kill: () => { diagnose('child_kill'); return invoke('kill_process_tree', { pid: child.pid }) },
    terminate: () => { diagnose('child_terminate'); return invoke('terminate_process', { pid: child.pid }) },
    writeLine: (line: string) => {
      if (/[\r\n]/.test(line)) return Promise.reject(new Error('writeLine must be a single JSON line'))
      const written = writing.then(() => child.write(line + '\n'))
      writing = written.catch(() => {})
      return written
    },
  }
}

/**
 * desktop app 自体の版数（`tauri.conf.json5` 由来）。doggies core の版数
 * （getCoreVersion）とは独立して管理されるため対で提供する。tauri API の
 * import を lib に閉じるための薄いラッパー（#1015）。
 */
export function getDesktopVersion(): Promise<string> {
  return getVersion()
}

// doggies core は 1 セッション中バージョンが変わらないため、設定画面を開き直す
// たびに同梱 core/uv run のサブプロセスを再起動しないようメモ化する。失敗時は
// キャッシュを残さず次回呼び出しで再試行できるようにする。
let cachedCoreVersion: Promise<string> | null = null

/**
 * doggies core（同梱 core / dev 実行）の版数を `--version` 出力から取得する（#953 AC-6）。
 * desktop app 自体の版数（`tauri.conf.json5` 由来）とは独立して管理されているため、
 * 実行時に問い合わせる（静的な対応表は grill 決定により持たない）。
 */
export function getCoreVersion(repoRoot: string): Promise<string> {
  if (!cachedCoreVersion) {
    cachedCoreVersion = (async () => {
      const command = import.meta.env.DEV
        ? Command.create('exec-doggies', ['run', '--project', repoRoot, 'doggies', '--version'])
        : Command.create(BUNDLED_CORE_COMMAND, ['--version'])
      const output = await command.execute()
      return output.stdout.trim()
    })().catch((e: unknown) => {
      cachedCoreVersion = null
      throw e
    })
  }
  return cachedCoreVersion
}

// テスト専用の内部実装 export（`doggies.test.ts`/`doggies-sidecar.test.ts` から使う）。
export const __testing = {
  LineBuffer,
  resetCoreVersionCache: () => {
    cachedCoreVersion = null
  },
}
