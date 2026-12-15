// 議事録の確認台帳（`status`、LLM 不使用、#2583）などの起動ラッパー。
//
// Conversation transport is owned by doberman-jobs.ts. These are finite host commands.

import { spawnDoggies, type DoggiesEnvelope, type DoggiesHandle } from './doggies'
import { isRecord, str } from './json-guards'
import { spawnLlmDoggies } from './llm-backend'

/** 整備（`doberman patrol --target`）の対象。CLI の `--target` の選択肢の鏡（#3208・#3250）。 */
export type DobermanSniffTarget = 'minutes' | 'work' | 'data'
/** `doberman sniff` が `--target` 無しで数える対象（`sniff._TARGETS` の順）。 */
export const DOBERMAN_SNIFF_TARGETS: readonly DobermanSniffTarget[] = ['minutes', 'work', 'data']

/** 形の合わないタグ（書き換えない。消せば次の整備が付け直す）。reasons は理由の名前（画面が説明に直す）。 */
export type DobermanMismatchedTag = { path: string; reasons: string[] }
/** 同じ ID のタグが 2 か所以上にあり、どれが元か決められない（整備はどれも書き換えない）。 */
export type DobermanDuplicateId = { id: string; paths: string[] }
/** ID を値に持つ Property（field。previous_work・routine）の指す先（target）が、その型の目次に無い。 */
export type DobermanBrokenLink = { path: string; field: string; target: string }

/**
 * `sniff --json` の対象ごとの件数（`commands/doberman/sniff.py` が正本。数え方は patrol と同じ関数、Issue #90・#94）。
 * incomplete はタグを書く物（タグの無い物と欠けたタグ）、absent はそのうちタグの無い物。tagged は型の定義に合うタグの
 * 付いた物（揃ったタグと欠けたタグ。目次の行ではなくタグを数えるので、目次が古くても今の数、Issue #115）。mismatched は
 * 形の合わないタグ、unreadable はタグを読めない物。どちらも整備では直らない。
 * 一覧（mismatched_items・duplicates・broken_links）は先頭 20 件までで、総数は mismatched・duplicates_total・
 * broken_links_total。数えていない（対象フォルダが無い・整理ルールが拒否された）ときは一覧の欄ごと無い。
 * movable は移す予定の件数（`patrol --dry-run` と同じ判定）。行き先は bury.layout で決まる。
 * index: current = 最新 / stale = 作り直せば変わる / unmarked = 人が書いた目次（上書きしない）/
 * {対象}_dir_missing / skipped = MAINTENANCE.md が拒否されたので数えていない（件数は 0）。
 */
type DobermanTagSniffCounts<Target extends string> = {
  incomplete: number
  absent: number
  complete: number
  tagged: number
  mismatched: number
  unreadable: number
  index: 'current' | 'stale' | 'unmarked' | `${Target}_dir_missing` | 'skipped'
  mismatched_items?: DobermanMismatchedTag[]
  duplicates?: DobermanDuplicateId[]
  duplicates_total?: number
  broken_links?: DobermanBrokenLink[]
  broken_links_total?: number
  movable?: number
  maintenance?: DobermanSniffMaintenance
  bury?: DobermanSniffBuryPlan
}

/**
 * その対象を数えたか。対象フォルダが無い（{対象}_dir_missing）・整理ルールが拒否された（skipped）ときは数えておらず、
 * 件数は 0 が入っているだけ。
 */
export function isCounted(counts: Pick<DobermanTagSniffCounts<string>, 'index'>): boolean {
  return counts.index !== 'skipped' && !counts.index.endsWith('_dir_missing')
}

export type DobermanMinutesSniffCounts = DobermanTagSniffCounts<'minutes'>
export type DobermanWorkSniffCounts = DobermanTagSniffCounts<'work'>
/** データは、bury.layout が maintenance のときだけ movable を画面に出す（1 件ずつのフォルダへの移動は出さない）。 */
export type DobermanDataSniffCounts = DobermanTagSniffCounts<'data'>

/** 数えられなかった対象は `{ error }` だけになる。 */
type DobermanSniffCountsError = { error: string }

/**
 * CLI が列挙した目次。pages はプロジェクト相対パス。target の routine はルーチンの目次で、作業を調べたときだけ
 * 並ぶ（Issue #94。ルーチンは整備の対象ではない）。
 */
export type DobermanIndex = { target: DobermanSniffTarget | 'routine'; pages: string[] }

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
  /** MAINTENANCE.md が拒否されたら、移動も TAG.md も目次もしていない（tag.outcome は maintenance_rejected、#3393）。 */
  maintenance?: DobermanSniffMaintenance
  /** 移動の段（月・年のフォルダ #3308、MAINTENANCE.md のフォルダ #3393）。 */
  bury: DobermanSniffMoveReport
  tag: {
    outcome: 'processed' | 'limit_zero' | 'nothing_to_do' | 'work_dir_missing' | 'maintenance_rejected'
    processed: number
    written: number
    failed: number
    /** 補いきれなかった（TAG.md が無い・欠けている・読めない）作業の数。 */
    remaining: number
    results: { path: string; outcome: 'written' | 'changed' | 'skipped' | 'failed'; reason: string | null }[]
  }
  index: {
    path: string
    outcome: 'written' | 'unchanged' | 'refused_unmarked' | 'write_failed' | 'work_dir_missing' | 'skipped'
    reason: string | null
    listed: number
  }
}

/**
 * `patrol --target data` の結果（#3501。`commands/doberman/data_tags.py` が正本）。タグはフォルダごとの TAG.md、
 * 目次は `.doggies/index/data/ALL_INDEX.md`。理由（reason）は CLI の名前のまま（画面が説明に直す）。
 */
export type DobermanDataPatrolResult = {
  target: 'data'
  /** MAINTENANCE.md が拒否されたら、移動もタグも目次もしていない（tag.outcome は maintenance_rejected、#3393）。 */
  maintenance?: DobermanSniffMaintenance
  /** 直置きのファイルをしまう段（#3501）。画面は layout が maintenance のときだけ出す。 */
  bury?: DobermanSniffMoveReport
  tag: {
    outcome: 'processed' | 'limit_zero' | 'nothing_to_do' | 'data_dir_missing' | 'maintenance_rejected'
    /** LLM に聞いた回数（ファイル 1 件ごとと、フォルダごと）。 */
    processed: number
    /** 書いた TAG.md の数。 */
    written: number
    failed: number
    /** タグを作る・直すフォルダ、案件の項目が欠けているフォルダ、まだ調べていないデータの合計。 */
    remaining: number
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
  /** MAINTENANCE.md が拒否されたら、移動・補完・目次のどれもしていない（tag.outcome は maintenance_rejected、#3393）。 */
  maintenance?: DobermanSniffMaintenance
  /** 移動の段。 */
  bury: DobermanSniffMoveReport
  tag: {
    outcome: 'processed' | 'limit_zero' | 'nothing_to_do' | 'minutes_dir_missing' | 'maintenance_rejected'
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
 * 対象を整備する（`doberman patrol --json`、#3208）。タグの補完に LLM を使うので、backend はプロジェクトの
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

/** `patrol --due` が、変更なしを確認してから 60 分未満なので入力を調べ直さなかったと答える理由（#223）。 */
export const DOBERMAN_RECENTLY_CHECKED = 'recently_checked'

/** `patrol --due` の答え（{@link runDobermanPatrolDue}）。 */
export type DobermanPatrolDue = { due: boolean; reason: string; checkedAt?: string | null; last: DobermanPatrolRun | null }

/**
 * 自動整備の時期か（`doberman patrol --due`、#3489）。判断は CLI が持ち、画面は due と確認日時を見る
 * （reason は applog に残す）。例外は reason が {@link DOBERMAN_RECENTLY_CHECKED} のときで、到達による件数の
 * 数え直しを省く（#224）。checkedAt は片付いた確認の日時（ISO 8601、記録が無ければ null）で、まだ片付いていない
 * 確認しか無ければ CLI は送らず undefined（画面は前回の日時のまま、#225）。last は台帳の直近の一括整備の記録
 * （{@link dobermanPatrolRun}。台帳が無ければ null、#233）。reason・checkedAt は今回の判定で、last の reason・日時は前回の
 * 実行のもの。実行中の判定（reason running）でも last は書き始める前の前回の記録でありうるので、互いに読み替えない。
 */
export function runDobermanPatrolDue(options: { repoRoot: string; projectDir: string }): Promise<DobermanPatrolDue> {
  return runOneShot(options.repoRoot, ['doberman', 'patrol', '--due', '--json', '--', options.projectDir], (envelope) =>
    envelope.event === 'patrol_due'
      ? {
          due: envelope.payload.due === true,
          reason: envelope.payload.reason,
          checkedAt: envelope.payload.checked_at,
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
export type DobermanProposalLedger = { waiting: DobermanWaiting[]; checkFailed: boolean }

export type DobermanProposalCheck = 'checking' | 'baseline' | 'no_proposal' | 'failed'
/** tidy_start は、開いたときに割り当てた整理の会話。裏で起動して text を送る（#3735）。 */
export type DobermanTidyStart = { chat_key: string; text: string }
/** key_context は判定のときに数えた基本文脈の字数で、sniff と同じ形（#224）。旧 CLI は返さない。 */
export type DobermanProposalStart = { waiting?: DobermanWaiting[]; tidy_start?: DobermanTidyStart; key_context?: DobermanKeyContextSize } & (
  | { status: 'checking'; chat_key: string; title: string }
  | { status: Exclude<DobermanProposalCheck, 'checking'> }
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

export function runDobermanContextProposalStart(options: { repoRoot: string; projectDir: string }): Promise<DobermanProposalStart> {
  return runOneShot(options.repoRoot, ['doberman', 'context-proposal', '--', options.projectDir], envelope =>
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
}

/**
 * 直近の一括整備 1 回の記録（台帳 patrol.json の `last`。`patrol --due` の `last` と `patrol_all_completed` の本体は
 * 同じ形、#233）。outcome が done でも、対象の state が left・rejected なら整備しきれていない（#226）。running は
 * 実行中か落ちて終わらなかった、stopped_by_user は利用者の停止（`--stopped` が書く）。trigger は手動か自動か（#226。
 * 古い台帳には無い）。started_at・finished_at は実行の日時で、変更の有無を確かめた日時（checked_at）とは別。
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
 * 無い。checked_at は自動整備を終えて確認が片付いたときだけ CLI が添える確認日時（#225）。画面はこれを直接読まず、
 * 受け取り口が {@link DobermanPatrolAllResult} に直して渡す（#233）。
 */
export type DobermanPatrolAllPayload = Omit<Partial<DobermanPatrolRun>, 'outcome'> & {
  outcome: string
  checked_at?: string | null
}

/**
 * 一括整備の終わり（{@link runDobermanAutoPatrol} の onResult）。outcome・reason は知らせのままで、始めなかったときの
 * reason は始めなかった理由（running など）。run は実行の記録で、案件を開いたときの {@link DobermanPatrolDue} の last と
 * 同じ形（始めなかったときは outcome done でも null、#233）。checkedAt は確認が片付いたときだけ届く日時（送られなければ
 * undefined、null は記録なし、#225）。
 */
export type DobermanPatrolAllResult = {
  outcome: string
  reason: string | null
  checkedAt?: string | null
  run: DobermanPatrolRun | null
}

/**
 * 案件を開いたときの `patrol_due.last` と、終了の知らせ `patrol_all_completed` を、同じ一括整備の記録として読む（#233）。
 * run_id と対象の表が無いもの（台帳なし・始めなかった知らせ）は実行の記録ではないので null。
 */
export function dobermanPatrolRun(value: DobermanPatrolAllPayload | null | undefined): DobermanPatrolRun | null {
  if (!value || !str(value.run_id) || !isRecord(value.targets)) return null
  const run = { ...value }
  delete run.checked_at  // 終了の知らせだけが添える確認日時で、実行の記録ではない
  return run as DobermanPatrolRun
}

/** 終了の知らせを画面向けの形に直す（{@link runDobermanAutoPatrol} の受け取り口が使う、#233）。 */
export function dobermanPatrolAllResult(payload: DobermanPatrolAllPayload): DobermanPatrolAllResult {
  return { outcome: payload.outcome, reason: payload.reason ?? null, checkedAt: payload.checked_at, run: dobermanPatrolRun(payload) }
}

/**
 * 一括整備。既定は自動整備（`doberman patrol --auto --json`、#3489）で必要な対象だけ、manual なら利用者が押した
 * 手動の一括整備（`--all`、#226）で全対象を整備する。未整備が無くなるまで CLI が繰り返す。onResult は最後の
 * `patrol_all_completed` を {@link DobermanPatrolAllResult} に直したもの（#233）。`cancel()` は patrol と同じくプロセスツリーごと落とす。
 */
export function runDobermanAutoPatrol(options: {
  repoRoot: string
  projectDir: string
  manual?: boolean
  onResult: (result: DobermanPatrolAllResult) => void
  onClose: () => void
  onError: (error: unknown) => void
}): { cancel: () => void } {
  let handle: DoggiesHandle | null = null
  let killRequested = false
  spawnLlmDoggies({
    repoRoot: options.repoRoot,
    projectDir: options.projectDir,
    args: ['doberman', 'patrol', options.manual ? '--all' : '--auto', '--json', '--', options.projectDir],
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
      return { unreviewed, sniff, ...(key_context && { key_context }), ...(indexes && { indexes }) }
    }
    if (!onProgress) return undefined
    if (envelope.event === 'sniff_unreviewed') {
      const { unreviewed, targets, indexes, key_context } = envelope.payload
      partial = { unreviewed, sniff: {}, ...(key_context && { key_context }), ...(indexes && { indexes }), pending: targets }
      onProgress(partial)
    } else if (envelope.event === 'sniff_counted' && partial) {
      const { target, counts } = envelope.payload
      partial = { ...partial, sniff: { ...partial.sniff, [target]: counts }, pending: partial.pending?.filter(t => t !== target) }
      onProgress(partial)
    }
    return undefined
  })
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
