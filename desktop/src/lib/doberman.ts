// 議事録の確認台帳（`status`、LLM 不使用、#2583）などの起動ラッパー。
//
// Conversation transport is owned by doberman-jobs.ts. These are finite host commands.

import { appendAppLog } from './app-log'
import { spawnDoggies, type DoggiesEnvelope, type DoggiesHandle } from './doggies'
import { isRecord, str } from './json-guards'
import { spawnLlmDoggies } from './llm-backend'

/** 整備の対象。CLI の `--target` の選択肢の鏡（#3208・#3250）。Desktop は結果を読むだけで、対象別には起動しない（#236）。 */
export type DobermanSniffTarget = 'minutes' | 'work' | 'data'

/** 形の合わないタグ（書き換えない。消せば次の整備が付け直す）。reasons は理由の名前（画面が説明に直す）。 */
export type DobermanMismatchedTag = { path: string; reasons: string[] }
/** 同じ ID のタグが 2 か所以上にあり、どれが元か決められない（整備はどれも書き換えない）。 */
export type DobermanDuplicateId = { id: string; paths: string[] }
/** ID を値に持つ Property（field。previous_work・routine）の指す先（target）が、その型の目次に無い。 */
export type DobermanBrokenLink = { path: string; field: string; target: string }

/**
 * 整備では直らないタグの問題（Issue #94・#115）。一括整備が台帳の対象ごとの記録に残す（`patrol_all.py` の `_problems`、
 * #237。形は `sniff --json` の対象ごとの欄と同じ）。mismatched は形の合わないタグ、unreadable はタグを読めない物の件数。
 * 一覧（mismatched_items・duplicates・broken_links）は先頭 20 件までで、総数は mismatched・duplicates_total・
 * broken_links_total。
 */
export type DobermanTagProblems = {
  mismatched: number
  unreadable: number
  mismatched_items?: DobermanMismatchedTag[]
  duplicates?: DobermanDuplicateId[]
  duplicates_total?: number
  broken_links?: DobermanBrokenLink[]
  broken_links_total?: number
}

/**
 * CLI が列挙した目次。pages はプロジェクト相対パス。target の routine はルーチンの目次（Issue #94。ルーチンは整備の
 * 対象ではない）。
 */
export type DobermanIndex = { target: DobermanSniffTarget | 'routine'; pages: string[] }

/**
 * 案件のフォルダ構成 MAINTENANCE.md の要約（`patrol --json`・`sniff --json`・`overview --json` の `maintenance`、#3393・
 * #3613。`commands/doberman/maintenance.py` の summary が正本）。無ければ欄ごと無い。説明と基準の本文は含まない。
 * rejected なら patrol はその対象の処理全体を止める。reason は理由の名前（schema なら keyword も）、location は場所。
 * CLI の message は日本語だけなので、画面は reason・keyword から説明を引く。
 */
export type DobermanSniffMaintenance = {
  path: string
  outcome: 'loaded' | 'rejected'
  organize: string | null
  reserved_folder_name?: string
  folders: string[]
  reason: string | null
  keyword: string | null
  location: string | null
}

/** 基本文脈の字数（#3677。`context_files.key_context_size` が正本で、会話の前置と同じ数）。 */
export type DobermanKeyContextSize = {
  files: Record<string, number>
  total: number
  limit: number
  over: boolean
  unreadable: string[]
}

/**
 * 整備欄が出すもの（`doberman overview --json`、#237）。資料を数えず、目次の場所、対象ごとの対象フォルダの有無と
 * 整理ルールの要約（無ければ maintenance が無い）、基本文脈の字数、返事待ちの会話（台帳が無ければ null）だけを読む。未整備の件数と
 * 整備では直らない問題は含まない（問題は直近の一括整備の記録 {@link DobermanPatrolTargetRun} の problems）。
 */
export type DobermanOverview = {
  indexes: DobermanIndex[]
  targets: Partial<Record<DobermanSniffTarget, { folder: boolean; maintenance?: DobermanSniffMaintenance }>>
  key_context: DobermanKeyContextSize
  waiting: DobermanWaiting[] | null
}

/** 整備欄の読み取り（`doberman overview`。読むだけで LLM も資料の走査も無い、#237）。 */
export function runDobermanOverview(options: { repoRoot: string; projectDir: string }): Promise<DobermanOverview> {
  return runOneShot(options.repoRoot, ['doberman', 'overview', '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'overview_completed' ? envelope.payload : undefined
  )
}

/**
 * `patrol --due` の答え（{@link runDobermanPatrolDue}）。proposal は、資料を調べ直した確認でだけ載るキーコンテクストの
 * 提案の判定（{@link runDobermanContextProposalStart} と同じ形、#249）。載らなければ画面は提案の判定も会話の起動もしない。
 */
export type DobermanPatrolDue = { due: boolean; reason: string; checkId?: string; last: DobermanPatrolRun | null; proposal?: DobermanProposalStart }

/**
 * 自動整備の時期か（`doberman patrol --due`、#3489）。判断は CLI が持ち、画面は due を見る
 * （reason は applog に残すだけで、画面の読み取りの要否には使わない、#237）。確認日時は CLI の RunLog にだけ残り、知らせには
 * 載らない（#248）。last は台帳の直近の一括整備の記録
 * （{@link dobermanPatrolRun}。台帳が無ければ null、#233）。reason は今回の判定で、last の reason・日時は前回の
 * 実行のもの。実行中の判定（reason running）でも last は書き始める前の前回の記録でありうるので、互いに読み替えない。
 * checkId は変更ありの確認の識別子で、画面は中身を読まずに自動整備へそのまま渡す（{@link runDobermanAutoPatrol}、#238）。
 */
export function runDobermanPatrolDue(options: { repoRoot: string; projectDir: string }): Promise<DobermanPatrolDue> {
  return runOneShot(options.repoRoot, ['doberman', 'patrol', '--due', '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'patrol_due'
      ? {
          due: envelope.payload.due === true,
          reason: envelope.payload.reason,
          ...(envelope.payload.check_id ? { checkId: envelope.payload.check_id } : {}),
          ...(envelope.payload.proposal ? { proposal: envelope.payload.proposal } : {}),
          last: dobermanPatrolRun(envelope.payload.last),
        }
      : undefined
  )
}

/**
 * 開いたときに Doberman が無人で始め、返事を待っている会話（#3735）。consent は合意の仕方で、apply は「反映して」で
 * 機械が案の全文を書き、reply は返事のあと Doberman が合意した分を書く。
 */
export type DobermanWaiting = {
  kind: 'proposal' | 'tidy'
  chat_key: string
  consent: 'apply' | 'reply'
  /** 更新案の版（案を出したターンの鍵）。整備カードの見送りで台帳の案と照合する（Issue #120）。旧形式の案は null。 */
  revision?: string | null
}
export type DobermanProposalLedger = { waiting: DobermanWaiting[] }

/**
 * 更新案の判定と作成の最後の答え。failed は `patrol --due` の中の判定の失敗（reason は例外の型）か、画面が判定・会話の
 * 起動に失敗したこと。stopped は利用者が止めた、not_started は提案のロックを取れず作り始められなかった（#259）で、画面だけが
 * 使う（#260）。同じ入力の試行回数の上限は無い（#249）。
 */
export type DobermanProposalCheck = 'checking' | 'baseline' | 'no_proposal' | 'failed' | 'stopped' | 'not_started'
/** tidy_start は、開いたときに割り当てた整理の会話。裏で起動して text を送る（#3735）。 */
export type DobermanTidyStart = { chat_key: string; text: string }
/** key_context は判定のときに数えた基本文脈の字数で、sniff と同じ形（#224）。旧 CLI は返さない。 */
/** reason は判定の失敗（failed）の理由で、例外の型の名前（#249）。 */
export type DobermanProposalStart = { waiting?: DobermanWaiting[]; tidy_start?: DobermanTidyStart; key_context?: DobermanKeyContextSize; reason?: string } & (
  | { status: 'checking'; chat_key: string; title: string }
  // waiting は返事待ちの案（更新案・いまの版の整理案）があるので新しい案を作らなかった（#258）。状態には no_proposal で持つ
  | { status: 'baseline' | 'no_proposal' | 'failed' | 'waiting' }
)

/**
 * 整備カードの「提案を見送る」の結果（`doberman context-proposal --dismiss`、Issue #120）。会話も LLM も使わない。
 * dismissed 以外は台帳を変えない: revision_mismatch は別の画面で案が差し替わった、not_pending は返事待ちの案が無い、
 * busy は生成・修正中。
 */
export type DobermanProposalDismiss = {
  outcome: 'dismissed' | 'revision_mismatch' | 'not_pending' | 'busy'
  chat_key: string
  message: string
}

export function runDobermanDismissProposal(options: { repoRoot: string; projectDir: string; chatKey: string; revision?: string | null }): Promise<DobermanProposalDismiss> {
  // 版の無い旧形式の案は空文字で渡す。会話の返事（doberman-pane の submit）と同じ取り決めで、照合は台帳の側で 1 つ。
  return runOneShot(options.repoRoot, ['doberman', 'context-proposal', '--dismiss', options.chatKey, '--revision', options.revision ?? '', '--', options.projectDir], envelope =>
    envelope.event === 'context_proposal_dismissed' ? envelope.payload : undefined
  )
}

/**
 * 提案の判定を単独で起動する（`doberman context-proposal`）。案件に着いたときは {@link runDobermanPatrolDue} が同じ判定を
 * 行うので、ここは手動の「今すぐ整備する」（manual）と、返事待ちの案への回答の後（reply）に使う（#249・#258）。
 * trigger は CLI の RunLog で起動の理由を分けるだけで、判定は同じ。
 */
export function runDobermanContextProposalStart(options: { repoRoot: string; projectDir: string; trigger: 'manual' | 'reply' }): Promise<DobermanProposalStart> {
  return runOneShot(options.repoRoot, ['doberman', 'context-proposal', '--trigger', options.trigger, '--', options.projectDir], envelope =>
    envelope.event === 'context_proposal_started' ? envelope.payload : undefined
  )
}

/**
 * 一括整備 1 回の対象ごとの結果（台帳 patrol.json の `last.targets` の 1 件。`commands/doberman/patrol_all.py` の
 * `_fresh`・`_finish` が正本）。left は聞き終えても残りがある、rejected は整理ルールが拒否した、halted は止まった
 * （止めた理由は対象ではなく実行の reason にある）。failed は呼び出しの失敗の集計でファイル数とは限らない。
 * remaining の null は数えていない（不明）で、0 とは別。古い台帳で欠けた欄は欠けたまま（推測で埋めない、#233）。
 */
export type DobermanPatrolTargetRun = {
  state: 'pending' | 'running' | 'done' | 'rejected' | 'left' | 'halted'
  reason?: string | null
  batches?: number
  processed?: number
  written?: number
  failed?: number
  remaining?: number | null
  /** 整備では直らないタグの問題（#237）。古い台帳・目次を作り直さなかった対象（整理ルールの拒否など）には無い。 */
  problems?: DobermanTagProblems
}

/**
 * 直近の一括整備 1 回の記録（台帳 patrol.json の `last`。`patrol --due` の `last` と `patrol_all_completed` の本体は
 * 同じ形、#233）。outcome が done でも、対象の state が left・rejected なら整備しきれていない（#226）。running は
 * 実行中か落ちて終わらなかった、stopped_by_user は利用者の停止（`--stopped` が書く）。trigger は手動か自動か（#226。
 * 古い台帳には無い）。started_at・finished_at は実行の日時で、変更の有無を確かめた日時とは別（確認日時は CLI の RunLog だけ、#248）。
 */
export type DobermanPatrolRun = {
  run_id: string
  trigger?: 'auto' | 'manual'
  outcome: 'running' | 'done' | 'unfinished' | 'stopped_by_user'
  reason?: string | null
  started_at?: string | null
  finished_at?: string | null
  stopped_at?: string | null
  auto_stopped_at?: string | null
  targets: Partial<Record<DobermanSniffTarget, DobermanPatrolTargetRun>>
}

/**
 * CLI の終了の知らせ（`patrol_all_completed` の payload）。実行したなら {@link DobermanPatrolRun} の欄を持つ。実行中の
 * 整備がある・時期でないなどで始めなかったときは outcome done と始めなかった理由 reason だけで、run_id と targets が
 * 無い。画面はこれを直接読まず、受け取り口が {@link DobermanPatrolAllResult} に直して渡す（#233）。
 */
export type DobermanPatrolAllPayload = Omit<Partial<DobermanPatrolRun>, 'outcome'> & {
  outcome: string
}

/**
 * 一括整備の終わり（{@link runDobermanAutoPatrol} の onResult）。outcome・reason は知らせのままで、始めなかったときの
 * reason は始めなかった理由（running など）。run は実行の記録で、案件を開いたときの {@link DobermanPatrolDue} の last と
 * 同じ形（始めなかったときは outcome done でも null、#233）。
 */
export type DobermanPatrolAllResult = {
  outcome: string
  reason: string | null
  run: DobermanPatrolRun | null
}

/** 記録上の失敗があるか（呼び出しの失敗の集計で、ファイル数ではない）。 */
export const hasFailures = (entry: DobermanPatrolTargetRun) => (entry.failed ?? 0) > 0

/** 対象が整備しきれたとは言えないか（done でも記録上の失敗があれば問題とする）。 */
export const targetProblem = (entry: DobermanPatrolTargetRun) => entry.state !== 'done' || hasFailures(entry)

/**
 * 案件を開いたときの `patrol_due.last` と、終了の知らせ `patrol_all_completed` を、同じ一括整備の記録として読む（#233）。
 * run_id と対象の表が無いもの（台帳なし・始めなかった知らせ）は実行の記録ではないので null。
 */
export function dobermanPatrolRun(value: DobermanPatrolAllPayload | null | undefined): DobermanPatrolRun | null {
  if (!value || !str(value.run_id) || !isRecord(value.targets)) return null
  return value as DobermanPatrolRun
}

/** 終了の知らせを画面向けの形に直す（{@link runDobermanAutoPatrol} の受け取り口が使う、#233）。 */
export function dobermanPatrolAllResult(payload: DobermanPatrolAllPayload): DobermanPatrolAllResult {
  return { outcome: payload.outcome, reason: payload.reason ?? null, run: dobermanPatrolRun(payload) }
}

/**
 * 一括整備。既定は自動整備（`doberman patrol --auto --json`、#3489）で必要な対象だけ、manual なら利用者が押した
 * 手動の一括整備（`--all`、#226）で全対象を整備する。未整備が無くなるまで CLI が繰り返す。onResult は最後の
 * `patrol_all_completed` を {@link DobermanPatrolAllResult} に直したもの（#233）。`cancel()` は patrol と同じくプロセスツリーごと落とす。
 * checkId は自動整備を起こした `--due` の確認の識別子で、`--check-id` で CLI に返す。全対象を正常に終えたかと、それが
 * 最新の確認かの判定は CLI が持つ（#238）。手動の整備には渡さない。
 */
export function runDobermanAutoPatrol(options: {
  repoRoot: string
  projectDir: string
  manual?: boolean
  checkId?: string
  onResult: (result: DobermanPatrolAllResult) => void
  onClose: () => void
  onError: (error: unknown) => void
}): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  spawnLlmDoggies({
    repoRoot: options.repoRoot,
    projectDir: options.projectDir,
    args: [
      'doberman', 'patrol', ...(options.manual ? ['--all'] : ['--auto', ...(options.checkId ? ['--check-id', options.checkId] : [])]),
      '--json', '--', options.projectDir,
    ],
    onEvent: (envelope) => {
      if (envelope.event === 'patrol_all_completed') options.onResult(dobermanPatrolAllResult(envelope.payload))
      if (envelope.event === 'error') options.onError(new Error(envelope.payload.message))
    },
    onClose: options.onClose,
    onError: options.onError,
  })
    .then((h) => {
      handle = h
      if (killRequested) void h.kill().catch(() => {})
    })
    .catch((e: unknown) => options.onError(e))
  return {
    cancel: () => {
      killRequested = true
      void handle?.kill().catch(() => {})
    },
  }
}

/** 止めた自動整備を、利用者の停止として台帳に残す（`doberman patrol --stopped`、#3489）。プロセスが終わってから呼ぶ。 */
export function runDobermanPatrolStopped(options: { repoRoot: string; projectDir: string }): Promise<boolean> {
  return runOneShot(options.repoRoot, ['doberman', 'patrol', '--stopped', '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'patrol_stopped' ? envelope.payload.recorded === true : undefined
  )
}

export type DobermanSavedTurn = {
  chat_key?: string | null
  outcome?: string | null
  run_id: string
  at: string
  author: string | null
  session_id: string | null
  resume_session_id: string | null
  prompt: string
  reply: string
  proposal_revision?: string
  key_context_changed: boolean | null
  memory_changed: boolean | null
}

export type DobermanConversation = {
  id: string
  chat_key: string
  resumable?: boolean
  resume_reason?: string | null
  backend?: 'claude' | 'codex' | null
  /** 先頭ターンの記録日時（応答の保存時刻）。年月の分類に使う（#183）。 */
  started_at: string
  /** 最終ターンの記録日時。 */
  at: string
  author: string | null
  title: string
  /** 保存済みのターン数と最後のターン。本文は含まない。読込済みの本文が古いかの判定に使う（#183）。 */
  turn_count: number
  last_run_id: string
}

export type DobermanHistory = {
  conversations: DobermanConversation[]
  invalid: { file: string; reason: string }[]
  /** 一覧から外した旧形式（会話の鍵の無い記録）のターン数（#180）。ファイルは残る。 */
  legacy_skipped?: number
}

/** 保存済みの会話の一覧と継続可否を読む。本文は含まない（#183）。閲覧時には LLM を起動しない。 */
export function runDobermanListChats(options: { repoRoot: string; projectDir: string }): Promise<DobermanHistory> {
  return runOneShot(options.repoRoot, ['doberman', 'list-chats', '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'turns_listed' ? envelope.payload as DobermanHistory : undefined
  )
}

/**
 * 1 会話の保存済みターン（古い順）。会話を選んだときだけ読む（#183）。complete は、この会話のターンを欠けなく読めたか
 * （対象のターンが読めない・所属が合わないと偽。他の会話の破損では偽にならない）。
 */
export function runDobermanChatTurns(options: { repoRoot: string; projectDir: string; chatKey: string }): Promise<{ turns: DobermanSavedTurn[]; complete: boolean }> {
  return runOneShot(options.repoRoot, ['doberman', 'chat-turns', '--chat-key', options.chatKey, '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'saved_turns_listed' && envelope.payload.chat_key === options.chatKey ? { turns: envelope.payload.turns, complete: envelope.payload.complete === true } : undefined
  )
}

/** `doberman groom --json` の候補 1 件（#3203）。`reason_text` / `loses` は CLI の日本語（画面は rule で引く）。 */
export type DobermanGroomCandidate = {
  id: string
  rule: number
  path: string
  kind: 'file' | 'directory'
  size_bytes: number
  reason: string
  reason_text: string
  loses: string
  /** 規則 5（会話用フォルダ、#3364）だけ: 消すと続きができなくなるか（`lost`）、次に開くと書き戻すか（`restored`）。 */
  continuation?: 'restored' | 'lost'
  /** 規則 5 だけ: その会話を最後に使った日時（現地時刻、`YYYY-MM-DDTHH:MM:SS`）。 */
  last_used?: string
}

export type DobermanGroomPlan = {
  candidates: DobermanGroomCandidate[]
  excluded: { id?: string; rule?: number; path: string; reason: string }[]
  total_bytes: number
  plan_path: string
  notice: string
}

export type DobermanGroomReport = {
  deleted: { id: string; rule: number; path: string; size_bytes: number }[]
  kept: { id: string; rule?: number; reason: string }[]
  failed: { id: string; rule: number; path: string; reason: string }[]
  freed_bytes: number
}

/** `groom --json --progress` の途中経過 1 行（#3607）。走査の単位 1 つ分で、`rules` はその単位が調べた規則。 */
export type DobermanGroomScanned = {
  unit: 'sessions' | 'logs' | 'conversations'
  rules: number[]
  candidates: DobermanGroomCandidate[]
  total_bytes: number
}

/** 途中経過を組み立てたもの。調べ終えた規則と、その規則の候補（規則の順）。プランはまだ保存されていない。 */
export type DobermanGroomProgress = { scannedRules: number[]; candidates: DobermanGroomCandidate[] }

/**
 * 容量を減らせる候補を調べてプランを保存する（何も消さない。LLM 不使用。#3209）。
 * onProgress を渡すと `--progress` を付け、調べ終えた単位から組み立てて順に渡す（#3607）。結果は最後の
 * `groom_planned`（プランを保存した後にだけ出る）の内容で、途中経過の組み立てではない。
 */
export function runDobermanGroomPlan(options: {
  repoRoot: string
  projectDir: string
  onProgress?: (progress: DobermanGroomProgress) => void
}): Promise<DobermanGroomPlan> {
  const { onProgress } = options
  const args = ['doberman', 'groom', '--json', ...(onProgress ? ['--progress'] : []), '--', options.projectDir]
  let partial: DobermanGroomProgress = { scannedRules: [], candidates: [] }
  let done = false
  return runOneShot(options.repoRoot, args, (envelope) => {
    if (done) return undefined
    if (envelope.event === 'groom_planned') {
      done = true
      return envelope.payload
    }
    if (onProgress && envelope.event === 'groom_scanned') {
      const { rules, candidates } = envelope.payload
      partial = {
        scannedRules: [...new Set([...partial.scannedRules, ...rules])].sort((a, b) => a - b),
        // 単位どうしは規則を分け合わず、単位の中は規則・パスの順で届くので、規則の順に並べれば CLI の順と同じになる。
        candidates: [...partial.candidates, ...candidates].sort((a, b) => a.rule - b.rule),
      }
      onProgress(partial)
    }
    return undefined
  })
}

/**
 * 保存済みプランのうち、選んだ id だけを消す（LLM 不使用。#3209）。選んだものが 1 件でも消えなければ終了コードは 1
 * だが、この結果は同じく出る（消さなかったものは kept[]、消せなかったものは failed[]。#3256）。
 * 選択は標準入力の 1 行で渡す。引数に並べると、件数が多いとき Windows の引数の長さの上限を超えて起動できない（Issue #281）。
 */
export function runDobermanGroomApply(options: { repoRoot: string; projectDir: string; ids: string[] }): Promise<DobermanGroomReport> {
  if (options.ids.length === 0) return Promise.reject(new Error('groom: no candidate selected'))
  const args = ['doberman', 'groom', '--json', '--only-stdin', '--', options.projectDir]
  const stdinLine = JSON.stringify(options.ids)
  // 件数と大きさだけを残す。id の一覧と失敗の文言は載せない。読み方は `commands/doberman/groom.py` の「診断」。
  const size = `selected=${options.ids.length} args_chars=${args.join(' ').length} stdin_bytes=${new TextEncoder().encode(stdinLine).length + 1}`
  const log = (message: string) => { void appendAppLog(`[doberman-groom] ${message} ${size} project=${options.projectDir}`).catch(() => {}) }
  log('apply_started')
  return runOneShot(options.repoRoot, args, (envelope) => (envelope.event === 'groom_applied' ? envelope.payload : undefined), {
    stdinLine,
    onFailure: ({ stage, error, reason }) => {
      const osError = /\(os error (\d+)\)/.exec(String(error))?.[1] ?? 'none'
      log(`apply_failed stage=${stage} os_error=${osError}${reason ? ` reason=${reason}` : ''}`)
    },
  })
}

/** 標準の MAINTENANCE.md を置けなかった理由（`maintenance_init.py` の結果の名前）。 */
export type DobermanMaintenanceInitReason = 'exists' | 'rejected' | 'missing_target' | 'unsafe_entry' | 'io_error' | 'lock_busy'

/**
 * `doberman maintenance-init --json` の結果（#9。`commands/doberman/maintenance_init.py` が正本）。
 * dry_run なら planned に置く予定の対象と標準の要約（整理の方式・フォルダの名前と説明）、そうでなければ placed に置いた対象
 * （どちらでも同じ形で、使わない欄は空）。
 * reason が lock_busy なら、どの対象も書いていない。
 */
export type DobermanMaintenanceInitReport = {
  dry_run: boolean
  planned: { target: DobermanSniffTarget; path: string; organize: string | null; folders: { name: string; description: string }[] }[]
  placed: { target: DobermanSniffTarget; path: string }[]
  skipped: { target: DobermanSniffTarget; reason: DobermanMaintenanceInitReason | string; path: string }[]
  reason: DobermanMaintenanceInitReason | null
}

/** 選んだ対象について、置く予定の対象と標準の内容を調べる（何も書かない。LLM 不使用。#9）。 */
export function runDobermanMaintenanceInitPlan(options: { repoRoot: string; projectDir: string; targets: DobermanSniffTarget[] }): Promise<DobermanMaintenanceInitReport> {
  return runMaintenanceInit(options, ['--dry-run'])
}

/** 選んだ対象のうち、ファイルの無いものにだけ標準を置く（#9）。失敗があれば終了コードは 1 だが、結果は同じく出る。 */
export function runDobermanMaintenanceInitApply(options: { repoRoot: string; projectDir: string; targets: DobermanSniffTarget[] }): Promise<DobermanMaintenanceInitReport> {
  return runMaintenanceInit(options, [])
}

/** `--target` を付けずに呼ぶと CLI は全対象を扱うので、画面からは対象を必ず渡す。 */
function runMaintenanceInit(options: { repoRoot: string; projectDir: string; targets: DobermanSniffTarget[] }, mode: string[]): Promise<DobermanMaintenanceInitReport> {
  if (options.targets.length === 0) return Promise.reject(new Error('maintenance-init: no target selected'))
  const targets = options.targets.flatMap((target) => ['--target', target])
  return runOneShot(options.repoRoot, ['doberman', 'maintenance-init', ...mode, '--json', ...targets, '--', options.projectDir], (envelope) =>
    envelope.event === 'maintenance_initialized' ? envelope.payload : undefined
  )
}

/** 失敗した段階。start は起動か標準入力への送信、process は起動後の異常、cli は CLI の error、closed は結果なしの終了。 */
type OneShotFailure = { stage: 'start' | 'process' | 'cli' | 'closed'; error: unknown; reason?: string }

/** `onFailure` は、結果を返せなかった最初の原因で 1 回だけ呼ぶ。 */
function runOneShot<T>(
  repoRoot: string,
  args: string[],
  pick: (envelope: DoggiesEnvelope) => T | undefined,
  options: { stdinLine?: string; onFailure?: (failure: OneShotFailure) => void } = {},
): Promise<T> {
  return new Promise((resolve, reject) => {
    let settled = false
    const fail = (failure: OneShotFailure) => {
      if (settled) return
      settled = true
      options.onFailure?.(failure)
      reject(failure.error instanceof Error ? failure.error : new Error(String(failure.error)))
    }
    spawnDoggies({
      repoRoot,
      args,
      stdinLine: options.stdinLine,
      secretCapabilities: [],
      onEvent: (envelope) => {
        const value = pick(envelope)
        if (value !== undefined) {
          settled = true
          resolve(value)
        }
        if (envelope.event === 'error') {
          const { message, reason } = envelope.payload as { message: string; reason?: string }
          fail({ stage: 'cli', error: new Error(message), reason })
        }
      },
      onClose: () => fail({ stage: 'closed', error: new Error(`doggies ${args.slice(0, 2).join(' ')} closed without emitting a result`) }),
      onError: (error) => fail({ stage: 'process', error }),
    }).catch((error: unknown) => fail({ stage: 'start', error }))
  })
}

export function deleteDobermanChat(options: { repoRoot: string; projectDir: string; chatKey: string }): Promise<unknown> {
  return runOneShot(options.repoRoot, ['doberman', 'delete-chat', '--chat-key', options.chatKey, '--json', '--', options.projectDir], envelope => envelope.event === 'conversation_deleted' ? envelope.payload : undefined)
}
