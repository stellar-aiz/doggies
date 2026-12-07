// 議事録の確認台帳（`status`、LLM 不使用、#2583）などの起動ラッパー。
//
// Conversation transport is owned by doberman-jobs.ts. These are finite host commands.

import { spawnDoggies, type DoggiesEnvelope, type DoggiesHandle } from './doggies'
import { spawnLlmDoggies } from './llm-backend'

/** 整備（`doberman patrol --target`）の対象。CLI の `--target` の選択肢の鏡（#3208・#3250）。 */
export type DobermanSniffTarget = 'minutes' | 'work' | 'data'
/** `doberman sniff` が `--target` 無しで数える対象（`sniff._TARGETS` の順）。 */
export const DOBERMAN_SNIFF_TARGETS: readonly DobermanSniffTarget[] = ['minutes', 'work', 'data']

/**
 * `sniff --json` の `sniff.minutes`（#3208・#3399）。数え方は patrol と同じ関数。
 * index: current = 最新 / stale = 作り直せば変わる / unmarked = 人が書いた目次（上書きしない）/ minutes_dir_missing。
 * movable は移す予定の件数（`patrol --dry-run` と同じ判定）。行き先は bury.layout で決まる（月別フォルダか、
 * MAINTENANCE.md のフォルダ）。
 */
export type DobermanMinutesSniffCounts = {
  incomplete: number
  complete: number
  unsupported: number
  /** skipped = 整備定義か MAINTENANCE.md が拒否されたので数えていない（件数は 0）。 */
  index: 'current' | 'stale' | 'unmarked' | 'minutes_dir_missing' | 'skipped'
  movable?: number
  definition?: DobermanSniffDefinition
  maintenance?: DobermanSniffMaintenance
  bury?: DobermanSniffBuryPlan
}

/**
 * `sniff --json` の `sniff.work`（#3210。`commands/doberman/sniff.py` が正本）。incomplete は TAG.md が無い・
 * 欠けている・読めない（broken）作業の数。invalid は決まりに合わない値のある作業の数（patrol では直らない）。
 * index の unmarked は人が書いた目次（patrol は上書きしない）。fields_missing は TAG.md に整備定義の項目が欠けている
 * 作業の数（incomplete の内数、#3255）。
 */
export type DobermanWorkSniffCounts = {
  incomplete: number
  broken: number
  fields_missing?: number
  complete: number
  empty: number
  unsupported: number
  invalid: number
  /** skipped = 整備定義か MAINTENANCE.md が拒否されたので数えていない（件数は 0）。 */
  index: 'current' | 'stale' | 'unmarked' | 'work_dir_missing' | 'skipped'
  /** 移す予定の件数（`patrol --dry-run` と同じ判定、#3308）。行き先は bury.layout で決まる。 */
  movable?: number
  definition?: DobermanSniffDefinition
  maintenance?: DobermanSniffMaintenance
  bury?: DobermanSniffBuryPlan
}

/**
 * `sniff --json` の `sniff.data`（#3501）。中身を読まずに数える。incomplete はタグ（TAG.md）を作る・直すフォルダ、
 * unexamined はまだ調べていないデータ（直置きを含む）の数。fields_missing は TAG.md に整備定義の項目が欠けている
 * フォルダの数（#3255）。
 */
export type DobermanDataSniffCounts = {
  incomplete: number
  unexamined: number
  fields_missing?: number
  complete: number
  gone: number
  unsupported: number
  /** skipped = 整備定義か MAINTENANCE.md が拒否されたので数えていない（件数は 0）。 */
  index: 'current' | 'stale' | 'data_dir_missing' | 'skipped'
  definition?: DobermanSniffDefinition
  maintenance?: DobermanSniffMaintenance
  /** 移す予定の件数。画面は bury.layout が maintenance のときだけ使う（無いときの 1 件ずつのフォルダへの移動は出さない）。 */
  movable?: number
  bury?: DobermanSniffBuryPlan
}

/** 数えられなかった対象は `{ error }` だけになる。 */
type DobermanSniffCountsError = { error: string }

/** CLI が列挙した目次。pages は番号順のプロジェクト相対パス。 */
export type DobermanIndex =
  | { target: DobermanSniffTarget; pages: string[] }
  | { name: string; pages: string[] }

/**
 * 案件の整備定義の要約（`patrol --json` と `sniff --json` の `definition`、#3207）。本文・表示名・説明は含まない。
 * rejected なら patrol はその対象の処理全体を止める。reason は理由の名前（schema なら keyword も）、location は場所。
 */
export type DobermanSniffDefinition = {
  path: string
  outcome: 'absent' | 'loaded' | 'rejected'
  fields: string[]
  reason: string | null
  keyword: string | null
  location: string | null
}

/**
 * 案件のフォルダ構成 MAINTENANCE.md の要約（`patrol --json` と `sniff --json` の `maintenance`、#3393・#3613。
 * `commands/doberman/maintenance.py` の summary が正本）。無ければ欄ごと無い。説明と基準の本文は含まない。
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

/** 移動の段の行き先の種類（`bury.Report` の layout）。無ければ日付の整理。 */
export type DobermanBuryLayout = 'maintenance' | 'folder'

/**
 * しまう予定（`sniff --json` の `bury`）のうち画面が使う欄。layout が maintenance なら MAINTENANCE.md の一覧へ
 * 振り分ける（判断の無いものの数が judge.remaining）。folder はデータを 1 件ずつのフォルダへ移す。無ければ日付の整理。
 */
export type DobermanSniffBuryPlan = {
  layout?: DobermanBuryLayout
  judge?: { remaining: number }
}

/**
 * 移動の段（bury。議事録は #3205、作業は #3308）の 1 件。`kind: folder` は月のフォルダごとの移動、`work` は作業の
 * フォルダ 1 つ。
 */
type DobermanBuryMove = { kind: 'file' | 'folder' | 'work'; from: string; to: string; with?: string[] }

/** 移動の段の結果（議事録と作業で同じ形）。kept の理由・failed の理由は CLI の名前のまま（画面が説明に直す）。 */
export type DobermanSniffMoveReport = {
  /** maintenance = MAINTENANCE.md のフォルダへの振り分け（#3393）、folder = データの 1 件ずつのフォルダ。無ければ日付の整理。 */
  layout?: DobermanBuryLayout
  moved: DobermanBuryMove[]
  kept: { path: string; reason: string }[]
  failed: (DobermanBuryMove & { reason: string })[]
  /** 当月なので動かさなかった数。移動の段を走らせなかった（整備定義の拒否など）ときは null（#3257）。 */
  stayed_current_month: number | null
  unavailable?: string
}

export type DobermanTrackProposal =
  | { id: string; kind: 'candidate'; title: string; request: string; count: number; first?: string; last?: string }
  | { id: string; kind: 'no_hits' | 'same_hits' | 'unavailable'; titles: string[] }

export type DobermanSniffTrack = { candidates: number; reviews?: number; proposals?: DobermanTrackProposal[] } | { error: string }

/** `sniff --json` の `key_context`（#3677。`context_files.key_context_size` が正本で、会話の前置と同じ数）。 */
export type DobermanKeyContextSize = {
  files: Record<string, number>
  total: number
  limit: number
  over: boolean
  unreadable: string[]
}

/**
 * `doberman sniff --json` の結果（調べるだけ。何も書き換えず LLM も呼ばない、#3399）。unreviewed は古い順。
 * sniff は対象ごとの未整備の件数（#3208）。しまう予定 `bury` は、行き先と判断を待つ件数だけを使う（#3393）。
 */
export type DobermanMinutesStatus = {
  unreviewed: { path: string; kind: 'new' | 'revised' }[]
  /** 基本文脈（charter.md・stakeholders.md）の字数（#3677）。数えるのは CLI で、画面は数えない。旧 CLI は返さない。 */
  key_context?: DobermanKeyContextSize
  sniff?: {
    minutes?: DobermanMinutesSniffCounts | DobermanSniffCountsError
    work?: DobermanWorkSniffCounts | DobermanSniffCountsError
    data?: DobermanDataSniffCounts | DobermanSniffCountsError
  }
  /**
   * 一覧があればその件数。件数のみ返す旧 CLI では、候補と見直しの合計。
   */
  track?: { count: number; proposals?: DobermanTrackProposal[] } | { error: string }
  indexes?: DobermanIndex[]
  /** 途中経過（#3434）: まだ数え終えていない対象。無い・空なら、数える対象はすべて確定している。 */
  pending?: DobermanSniffTarget[]
  /**
   * 実行が完了せずに終わった（#3434。画面だけの状態で CLI は出さない）。previous なら、この実行からは何も届かず、
   * 表示しているのは前回数えた結果。pending の対象は数えられていない。
   */
  failed?: { reason: string; previous: boolean }
}

/** 1 回の整備で LLM に読ませる件数の上限の既定。画面の案内と実際の処理をずらさないよう、CLI へ明示して渡す。 */
export const DOBERMAN_PATROL_LIMIT = 20
/** 利用者が選べる件数（#3433）。まとまった滞留は 50 件で片付ける。 */
export const DOBERMAN_PATROL_LIMITS = [DOBERMAN_PATROL_LIMIT, 50] as const
export type DobermanPatrolLimit = (typeof DOBERMAN_PATROL_LIMITS)[number]
/** MAINTENANCE.md でしまう先を LLM に判断させる件数。選んだ件数によらず既定のまま（#3433）。 */
export const DOBERMAN_JUDGE_LIMIT = DOBERMAN_PATROL_LIMIT

/** `doberman patrol --json` の `patrol_completed` の payload。対象で形が違う。 */
export type DobermanPatrolResult = DobermanMinutesPatrolResult | DobermanWorkPatrolResult | DobermanDataPatrolResult

/**
 * `patrol --target work` の結果（#3210。`commands/doberman/work_tags.py` が正本）。理由（reason）は CLI の名前のまま
 * （画面が説明に直す）。
 */
export type DobermanWorkPatrolResult = {
  target: 'work'
  /** 整備定義が拒否されたら、移動も TAG.md も目次もしていない（tag.outcome は definition_rejected、#3255）。 */
  definition?: DobermanSniffDefinition
  /** MAINTENANCE.md が拒否されたら、移動も TAG.md も目次もしていない（tag.outcome は maintenance_rejected、#3393）。 */
  maintenance?: DobermanSniffMaintenance
  /** 移動の段（月・年のフォルダ #3308、MAINTENANCE.md のフォルダ #3393）。 */
  bury: DobermanSniffMoveReport
  tag: {
    outcome: 'processed' | 'limit_zero' | 'nothing_to_do' | 'work_dir_missing' | 'definition_rejected' | 'maintenance_rejected'
    processed: number
    written: number
    /** written のうち、既存の TAG.md に欠けた項目を書き足した作業の数（残りは作った・作り直した、#3295）。 */
    filled?: number
    failed: number
    /** 補いきれなかった（TAG.md が無い・欠けている・読めない）作業の数。 */
    remaining: number
    /** 読めなかった TAG.md を退避して作り直した作業。backup は backup_dir の中のファイル名。 */
    backed_up: { path: string; backup: string; reason: string | null }[]
    backup_dir: string
    results: { path: string; outcome: 'written' | 'changed' | 'skipped' | 'failed'; reason: string | null }[]
  }
  index: {
    path: string
    outcome: 'written' | 'unchanged' | 'refused_unmarked' | 'write_failed' | 'work_dir_missing' | 'skipped'
    reason: string | null
    works: number
  }
}

/**
 * `patrol --target data` の結果（#3501。`commands/doberman/data_tags.py` が正本）。タグはフォルダごとの TAG.md、
 * 目次は `.doggies/index/data/ALL_INDEX.md`。理由（reason）は CLI の名前のまま（画面が説明に直す）。
 */
export type DobermanDataPatrolResult = {
  target: 'data'
  /** 整備定義が拒否されたら、タグも目次も書いていない（tag.outcome は definition_rejected、#3255）。 */
  definition?: DobermanSniffDefinition
  /** MAINTENANCE.md が拒否されたら、移動もタグも目次もしていない（tag.outcome は maintenance_rejected、#3393）。 */
  maintenance?: DobermanSniffMaintenance
  /** 直置きのファイルをしまう段（#3501）。画面は layout が maintenance のときだけ出す。 */
  bury?: DobermanSniffMoveReport & {
    cached_explanations?: number
    judge?: { failed: number; unprocessed?: number }
  }
  tag: {
    outcome: 'processed' | 'limit_zero' | 'nothing_to_do' | 'data_dir_missing' | 'definition_rejected' | 'maintenance_rejected'
    /** LLM に聞いた回数（ファイル 1 件ごとと、フォルダごと）。 */
    processed: number
    /** 書いた TAG.md の数。 */
    written: number
    failed: number
    halted?: 'provider_rate_limited'
    unprocessed?: number
    /** タグを作る・直すフォルダ、案件の項目が欠けているフォルダ、まだ調べていないデータの合計。 */
    remaining: number
    /** 以前のメタデータから行を作った（LLM なし）データの数。 */
    reused: number
    /** 1 回に調べる量の上限（件数 files・合計バイト数 bytes）に達して止めたか（達しなければ null）。 */
    budget: 'files' | 'bytes' | null
    results: { path: string; outcome: 'written' | 'unchanged' | 'changed' | 'failed'; reason: string | null }[]
  }
  index: {
    path: string
    outcome: 'written' | 'unchanged' | 'data_dir_missing' | 'refused_unmarked' | 'write_failed' | 'skipped'
    reason: string | null
    /** 載せたフォルダの数。 */
    listed: number
  }
}

/** `patrol --target minutes` の結果（#3204・#3205・#3206）。 */
export type DobermanMinutesPatrolResult = {
  target: 'minutes'
  /** 整備定義が拒否されたら、移動・補完・目次のどれもしていない（tag.outcome は definition_rejected）。 */
  definition: DobermanSniffDefinition
  /** MAINTENANCE.md が拒否されたら、移動・補完・目次のどれもしていない（tag.outcome は maintenance_rejected、#3393）。 */
  maintenance?: DobermanSniffMaintenance
  /** 移動の段。 */
  bury: DobermanSniffMoveReport
  tag: {
    outcome: 'processed' | 'limit_zero' | 'nothing_to_do' | 'minutes_dir_missing' | 'definition_rejected' | 'maintenance_rejected'
    limit: number
    incomplete?: number
    processed: number
    written?: number
    changed?: number
    failed: number
    remaining: number
    unsupported?: { path: string; reason: string }[]
    results?: { path: string; outcome: 'written' | 'changed' | 'failed'; reason: string | null }[]
  }
  index: {
    path: string
    outcome: 'written' | 'unchanged' | 'refused_unmarked' | 'write_failed' | 'minutes_dir_missing' | 'skipped'
    reason: string | null
    listed: number
  }
}

/**
 * 対象を整備する（`doberman patrol --json`、#3208）。メタデータの補完に LLM を使うので、backend はプロジェクトの
 * 設定で起動する。結果は最後の 1 行だけで、途中経過は出ない。`cancel()` はプロセスツリーごと落とす
 * （書き終えた議事録はそのまま残り、次の実行は残りから続く）。
 */
export function runDobermanPatrol(options: {
  repoRoot: string
  projectDir: string
  target: DobermanSniffTarget
  limit?: DobermanPatrolLimit
  onResult: (result: DobermanPatrolResult) => void
  onClose: () => void
  onError: (error: unknown) => void
}): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  const limit = String(options.limit ?? DOBERMAN_PATROL_LIMIT)
  spawnLlmDoggies({
    repoRoot: options.repoRoot,
    projectDir: options.projectDir,
    args: ['doberman', 'patrol', '--json', '--target', options.target, '--limit', limit,
      '--judge-limit', String(DOBERMAN_JUDGE_LIMIT), '--', options.projectDir],
    onEvent: (envelope) => {
      if (envelope.event === 'patrol_completed') options.onResult(envelope.payload)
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

/**
 * 自動整備の時期か（`doberman patrol --due`、#3489）。判断は CLI が持ち、画面は due だけを見る
 * （reason は applog に残すだけ）。
 */
export function runDobermanPatrolDue(options: { repoRoot: string; projectDir: string }): Promise<{ due: boolean; reason: string }> {
  return runOneShot(options.repoRoot, ['doberman', 'patrol', '--due', '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'patrol_due' ? { due: envelope.payload.due === true, reason: envelope.payload.reason } : undefined
  )
}

/**
 * 開いたときに Doberman が無人で始め、返事を待っている会話（#3735）。consent は合意の仕方で、apply は「反映して」で
 * 機械が案の全文を書き、reply は返事のあと Doberman が合意した分を書く。
 */
export type DobermanWaiting = { kind: 'proposal' | 'tidy'; chat_key: string; consent: 'apply' | 'reply' }
export type DobermanProposalLedger = { waiting: DobermanWaiting[]; checkFailed: boolean }

export type DobermanProposalCheck = 'checking' | 'baseline' | 'no_proposal' | 'failed'
/** tidy_start は、開いたときに割り当てた整理の会話。裏で起動して text を送る（#3735）。 */
export type DobermanTidyStart = { chat_key: string; text: string }
export type DobermanProposalStart = { waiting?: DobermanWaiting[]; tidy_start?: DobermanTidyStart } & (
  | { status: 'checking'; chat_key: string; title: string }
  | { status: Exclude<DobermanProposalCheck, 'checking'> }
)

export function runDobermanContextProposalStart(options: { repoRoot: string; projectDir: string }): Promise<DobermanProposalStart> {
  return runOneShot(options.repoRoot, ['doberman', 'context-proposal', '--', options.projectDir], envelope =>
    envelope.event === 'context_proposal_started' ? envelope.payload : undefined
  )
}

/**
 * 自動整備（`doberman patrol --auto --json`、#3489）。未整備が無くなるまで CLI が繰り返す。onResult は最後の `patrol_all_completed` の
 * outcome（記録用）。`cancel()` は patrol と同じくプロセスツリーごと落とす。
 */
export function runDobermanAutoPatrol(options: {
  repoRoot: string
  projectDir: string
  onResult: (outcome: string) => void
  onClose: () => void
  onError: (error: unknown) => void
}): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  spawnLlmDoggies({
    repoRoot: options.repoRoot,
    projectDir: options.projectDir,
    args: ['doberman', 'patrol', '--auto', '--json', '--', options.projectDir],
    onEvent: (envelope) => {
      if (envelope.event === 'patrol_all_completed') options.onResult(envelope.payload.outcome)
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
  chat_key?: string | null
  resumable?: boolean
  resume_reason?: string | null
  backend?: 'claude' | 'codex' | null
  at: string
  author: string | null
  title: string
  turns: DobermanSavedTurn[]
}

export type DobermanHistory = {
  conversations: DobermanConversation[]
  invalid: { file: string; reason: string }[]
}

/** 保存済みのターンと継続可否を読む。閲覧時には LLM を起動しない。 */
export function runDobermanListChats(options: { repoRoot: string; projectDir: string }): Promise<DobermanHistory> {
  return runOneShot(options.repoRoot, ['doberman', 'list-chats', '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'turns_listed' ? envelope.payload as DobermanHistory : undefined
  )
}

/**
 * 未反映の議事録と未整備の件数を数える（`doberman sniff`。読むだけ。#2583・#3399）。整備の完了 `patrol_completed` とは別。
 * onProgress を渡すと `--progress` を付け、確定した分（未反映の議事録、対象ごとの件数）を組み立てて順に渡す（#3434）。
 * 結果は最後の `sniff_completed` の内容で、途中経過の組み立てではない。
 */
export function runDobermanSniff(options: {
  repoRoot: string
  projectDir: string
  onProgress?: (status: DobermanMinutesStatus) => void
  onProposalLedger?: (ledger: DobermanProposalLedger | undefined) => void
}): Promise<DobermanMinutesStatus> {
  const { onProgress, onProposalLedger } = options
  const args = ['doberman', 'sniff', '--json', ...(onProgress ? ['--progress'] : []), '--', options.projectDir]
  let partial: DobermanMinutesStatus | undefined
  return runOneShot(options.repoRoot, args, (envelope) => {
    if (envelope.event === 'sniff_completed' || envelope.event === 'sniff_unreviewed') {
      const { waiting, proposal_check_failed } = envelope.payload
      onProposalLedger?.(waiting === undefined ? undefined : { waiting, checkFailed: proposal_check_failed === true })
    }
    if (envelope.event === 'sniff_completed') {
      const { unreviewed, sniff, indexes, key_context } = envelope.payload
      const track = normalizeSniffTrack(envelope.payload.track)
      return { unreviewed, sniff, ...(key_context && { key_context }), ...(track && { track }), ...(indexes && { indexes }) }
    }
    if (!onProgress) return undefined
    if (envelope.event === 'sniff_unreviewed') {
      const { unreviewed, targets, indexes, key_context } = envelope.payload
      const track = normalizeSniffTrack(envelope.payload.track)
      partial = { unreviewed, sniff: {}, ...(key_context && { key_context }), ...(track && { track }), ...(indexes && { indexes }), pending: targets }
      onProgress(partial)
    } else if (envelope.event === 'sniff_counted' && partial) {
      const { target, counts } = envelope.payload
      partial = { ...partial, sniff: { ...partial.sniff, [target]: counts }, pending: partial.pending?.filter(t => t !== target) }
      onProgress(partial)
    }
    return undefined
  })
}

function normalizeSniffTrack(track?: DobermanSniffTrack): DobermanMinutesStatus['track'] {
  if (!track || 'error' in track) return track
  if (track.proposals) return { count: track.proposals.length, proposals: track.proposals }
  return { count: track.candidates + (track.reviews ?? 0) }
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
 */
export function runDobermanGroomApply(options: { repoRoot: string; projectDir: string; ids: string[] }): Promise<DobermanGroomReport> {
  if (options.ids.length === 0) return Promise.reject(new Error('groom: no candidate selected'))
  const only = options.ids.flatMap((id) => ['--only', id])
  return runOneShot(options.repoRoot, ['doberman', 'groom', '--json', ...only, '--', options.projectDir], (envelope) =>
    envelope.event === 'groom_applied' ? envelope.payload : undefined
  )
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

function runOneShot<T>(repoRoot: string, args: string[], pick: (envelope: DoggiesEnvelope) => T | undefined): Promise<T> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      repoRoot,
      args,
      secretCapabilities: [],
      onEvent: (envelope) => {
        const value = pick(envelope)
        if (value !== undefined) resolve(value)
        if (envelope.event === 'error') fail(new Error(envelope.payload.message))
      },
      onClose: () => reject(new Error(`doggies ${args.slice(0, 2).join(' ')} closed without emitting a result`)),
      onError: fail,
    }).catch(fail)
  })
}

export function deleteDobermanChat(options: { repoRoot: string; projectDir: string; chatKey: string }): Promise<unknown> {
  return runOneShot(options.repoRoot, ['doberman', 'delete-chat', '--chat-key', options.chatKey, '--json', '--', options.projectDir], envelope => envelope.event === 'conversation_deleted' ? envelope.payload : undefined)
}
