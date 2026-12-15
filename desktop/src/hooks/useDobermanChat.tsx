import { createContext, useContext, useEffect } from 'react'
import { translate as uiT } from '@/lib/i18n'
import type { DobermanConversation, DobermanHistory, DobermanKeyContextSize, DobermanMinutesStatus, DobermanSavedTurn, DobermanPatrolAllResult, DobermanPatrolLimit, DobermanPatrolResult, DobermanPatrolRun, DobermanProposalCheck, DobermanProposalDismiss, DobermanSniffTarget, DobermanWaiting } from '@/lib/doberman'
import type { DobermanJob } from '@/lib/doberman-jobs'
/**
 * 整備（`patrol`、#3208）の 1 実行。結果は次の実行を始めるまで残す。
 * 終わった後で件数が取り直されたら previous を立て、今の件数とは別の「前回の結果」として出させる（#3258）。
 */
export type DobermanPatrolJob = {
  status: 'running' | 'stopping' | 'completed' | 'stopped' | 'failed'
  startedAt: number
  /** 終わった時刻（完了・停止・失敗）。 */
  finishedAt?: number
  /** 終わったときに始めた件数の取り直しの番号。これより後の取り直しが届いたら previous にする。 */
  countSeq?: number
  previous?: boolean
  result?: DobermanPatrolResult
  error?: string
}
/**
 * 一括整備（`patrol --auto`・`--all`、#3489）の 1 実行。終わったら消える（「作業」の一覧では終了の行に移る）。
 * manual は利用者が「今すぐ整備する」で始めた手動の実行（#226）。自動と同じく案件ごとに 1 本で、ほかの整備と重ねない。
 */
export type DobermanAutoPatrolJob = { status: 'running' | 'stopping'; startedAt: number; manual?: boolean }
/**
 * 手動の一括整備（#226）の終わり方。次に押すまで残す。completed は CLI が完了と答えた（対象に left・rejected が
 * 残りうる）、unfinished は止まった対象がある、busy はほかの整備が動いていて始めなかった。
 */
export type DobermanManualPatrol = {
  status: 'completed' | 'unfinished' | 'stopped' | 'failed' | 'busy'
  finishedAt: number
  result?: DobermanPatrolAllResult
  error?: string
}
/**
 * 案件の最終確認日時（#225）。checkedAt は変更の有無を最後に正常に確かめた日時（ISO 8601）で、null は記録なし（未確認）、
 * undefined はまだ受け取っていない。取得の失敗は {@link DobermanLastPatrol} の failed に出す（同じ問い合わせなので、#235）。
 */
export type DobermanPatrolCheck = { checkedAt?: string | null }
/**
 * 案件の直近の一括整備（#235）。整備欄はこれだけで結果を描き、件数の数え直しには依らない。
 * run は台帳の `last`（案件を開いたときの判定）か終了の知らせの記録で、どちらも同じ形（#233）。null は記録を確認できない
 * （台帳なし・読めない。未実行とは断定しない）、undefined はまだ受け取っていない。failed は問い合わせ自体の失敗で、既知の
 * run は残す。ended は今回の実行が終わりの記録なしで終わったこと（利用者の停止・起動の失敗）で、そのときは前回の run を
 * 今回の結果として見せないよう run を持たない。停止の recorded は CLI の `--stopped` の答え（記録できたか）、error はその失敗。
 */
export type DobermanLastPatrol = {
  run?: DobermanPatrolRun | null
  failed?: string
  ended?: { status: 'stopped'; recorded: boolean | 'error' } | { status: 'failed'; error: string }
}
export type DobermanProposalStatus =
  | { status: DobermanProposalCheck }
  | { status: 'reply_pending'; chatKey: string; consent: DobermanWaiting['consent']; revision?: string | null }
/** 開いたときの整理の提案（#3735）。checking は裏で作成中、proposed は出し終えて返事を待っている。 */
export type DobermanTidyStatus = { status: 'checking' } | { status: 'proposed'; chatKey: string; consent: DobermanWaiting['consent'] }
type DobermanPendingRequest = {
  kind: DobermanWaiting['kind']
  chatKey: string
  consent: DobermanWaiting['consent']
}

/** 整備の「キーコンテクスト」から開いて返事ができる依頼を、カードの表示順で返す（Issue #121）。 */
export function pendingRequests(proposal?: DobermanProposalStatus, tidy?: DobermanTidyStatus): DobermanPendingRequest[] {
  const requests: DobermanPendingRequest[] = []
  if (proposal?.status === 'reply_pending') {
    requests.push({ kind: 'proposal', chatKey: proposal.chatKey, consent: proposal.consent })
  }
  if (tidy?.status === 'proposed') {
    requests.push({ kind: 'tidy', chatKey: tidy.chatKey, consent: tidy.consent })
  }
  return requests
}

export type DobermanChatContextType = {
  jobs: Record<string, DobermanJob>
  selected: Record<string, string>
  drafts: Record<string, string>
  errors: Record<string, string>
  /** 処理中（送信準備・再開・削除）の会話 key → projectDir。job が現れる前の会話も一覧に残すのに使う（#3384）。 */
  pending: Record<string, string>
  histories: Record<string, { loading: boolean; data?: DobermanHistory; error?: string }>
  /**
   * 一覧の 1 行に対応する保存済みの本文（#183）。fresh は、読んだときの一覧の行（ターン数と最後のターン）が今の行と同じか。
   * complete は、最後に読めた本文がこの会話のターンを欠けなく含むか。読み直し中は前回の本文と complete を残す。
   * 画面は直接使わず `useSavedTurns` を通す。
   */
  savedTurnsOf: (projectDir: string, conversation: DobermanConversation) => DobermanSavedTurnsEntry | undefined
  /** 一覧の 1 行の本文を読む。`useSavedTurns` が呼ぶ。 */
  loadSavedTurns: (projectDir: string, conversation: DobermanConversation) => void
  minutes: Record<string, DobermanMinutesStatus>
  /**
   * 案件ごとの基本文脈の字数（#224）。件数の数え直し（sniff）と開いたときの判定のうち、後に届いた方の値。
   * 数え直しを省いた案件でも、判定が数えた字数を出せる。
   */
  keyContexts: Partial<Record<string, DobermanKeyContextSize>>
  proposalStatus: Partial<Record<string, DobermanProposalStatus>>
  tidyStatus: Partial<Record<string, DobermanTidyStatus>>
  /**
   * 案件の会話一覧を取る（#189）。取得中なら何もしない。`first`（パネルを表示した）は取得済みの一覧を使い回し、
   * 未取得・失敗だけのときに取る。`retry`（再試行）と `unlisted`（一覧に無い終了済みの会話を選んだ）は取り直す。
   */
  refreshHistory: (projectDir: string, reason?: HistoryRefreshReason) => void
  refreshMinutes: (projectDir: string) => void
  /**
   * 返事待ちの更新案を、会話を開かずに見送る（Issue #120）。表示していた案の版を渡し、終わったら台帳を読み直す。
   * 起動に失敗したら reject する。
   */
  dismissProposal: (projectDir: string) => Promise<DobermanProposalDismiss>
  select: (projectDir: string, key: string) => void
  newChat: (projectDir: string) => void
  setDraft: (key: string, text: string) => void
  /**
   * onSent は入力欄の下書きを消すのと同じ時点（実際に送れたとき）に呼ぶ。添付の下書きを消すのに使う（#3357）。
   * 保存済み・終了済みの会話は、同じ鍵と保存された backend で再開してから送る（#188）。
   */
  send: (projectDir: string, key: string, text: string, reviewMinutes?: boolean, preserveDraft?: boolean, onSent?: () => void, proposalRevision?: string) => Promise<boolean>
  cancelPending: (key: string) => void
  cancel: (job: DobermanJob) => Promise<void>
  remove: (projectDir: string, key: string) => Promise<boolean>
  /** projectDir → 対象 → 整備の実行。寿命は provider が持ち、画面を閉じても止めない（#3208）。 */
  patrols: Record<string, Partial<Record<DobermanSniffTarget, DobermanPatrolJob>>>
  /** limit は利用者が選んだ 1 回の件数（#3433）。省略すると既定の 20 件。 */
  startPatrol: (projectDir: string, target: DobermanSniffTarget, limit?: DobermanPatrolLimit) => void
  stopPatrol: (projectDir: string, target: DobermanSniffTarget) => void
  /**
   * projectDir → 自動整備の実行（#3489）。プロジェクトに到達したら CLI に時期を尋ね、時期なら起動する。寿命は provider が
   * 持ち、プロジェクトやタブを離れても止めない。動いている間は同じプロジェクトの手動の整備を始めない。
   */
  autoPatrols: Record<string, DobermanAutoPatrolJob>
  stopAutoPatrol: (projectDir: string) => void
  /** 「今すぐ整備する」（#226）。動いている整備があれば始めない。止めるのは stopAutoPatrol。 */
  startManualPatrol: (projectDir: string) => void
  manualPatrols: Record<string, DobermanManualPatrol>
  /** projectDir → 最終確認日時（#225）。到達時の判定と自動整備の完了の知らせから得る。 */
  patrolChecks: Record<string, DobermanPatrolCheck>
  /**
   * projectDir → 直近の一括整備（#235）。到達時の判定（`patrol --due` の last）と一括整備の終わりから得る。後から届いた
   * 古い判定の答えでは、それより新しい記録を戻さない。
   */
  lastPatrols: Record<string, DobermanLastPatrol>
}
/** 保存済みの本文の 1 件（#183）。 */
export type DobermanSavedTurnsEntry = { fresh: boolean; loading: boolean; turns?: DobermanSavedTurn[]; complete: boolean; error?: string }
/** 本文が今の一覧の行に欠けなく揃ったか。画面の表示（useSavedTurns）と送信直前の確認（#188）で共有する。 */
export const savedBodyReady = (entry: DobermanSavedTurnsEntry | undefined) => !!entry?.turns && entry.fresh && entry.complete && !entry.loading

export type HistoryRefreshReason = 'first' | 'retry' | 'unlisted'

export const DobermanChatContext = createContext<DobermanChatContextType | null>(null)
export function useDobermanChat() {
  const context = useContext(DobermanChatContext)
  if (!context) throw new Error('useDobermanChat must be used within DobermanChatProvider')
  return context
}

/**
 * 選んだ保存済みの会話の本文（#183）。一覧は本文を持たないので、ここで読み、一覧の行が変わったら読み直す。
 * ready は本文が今の一覧の行に欠けなく揃ったか。返信の版は表示中のターンから取るので、読み直し中・欠けがあるときは
 * 送らせない（前回の本文は表示用に残す）。incomplete は読めた本文に欠けがあることで、画面は警告と再試行を出す。
 * conversation が無い（保存前の会話）ときは読まず、ready は true。
 */
export function useSavedTurns(projectDir: string | undefined, conversation: DobermanConversation | undefined) {
  const { savedTurnsOf, loadSavedTurns } = useDobermanChat()
  const entry = projectDir && conversation ? savedTurnsOf(projectDir, conversation) : undefined
  const loading = !!entry?.loading
  const settled = !!entry?.fresh && !!(entry.turns || entry.error)
  useEffect(() => {
    if (!projectDir || !conversation || loading || settled) return
    loadSavedTurns(projectDir, conversation)
  }, [projectDir, conversation, loading, settled, loadSavedTurns])
  return {
    turns: entry?.turns,
    ready: !conversation || savedBodyReady(entry),
    loading,
    incomplete: !!entry?.turns && !entry.complete && !loading,
    error: entry?.error,
    retry: () => { if (projectDir && conversation) loadSavedTurns(projectDir, conversation) },
  }
}

/**
 * タブで知らせる、表示中の案件の返事待ちの依頼の件数と、その意味の文言（#2583、Issue #121）。
 * タブの数字（読み上げ名）と説明は、どちらもこの 1 つの値を読む。タブの組み方はパネルが持つ（Issue #124）。
 * 言語の切り替えで文言を描き直すのは、呼ぶ側の `useUiTranslation()` に任せる。
 */
export function useDobermanTabNotice(projectDir: string): { count: number; label: string } {
  const { proposalStatus, tidyStatus } = useDobermanChat()
  const count = pendingRequests(proposalStatus[projectDir], tidyStatus[projectDir]).length
  return { count, label: uiT('確認待ちの依頼 {{count}} 件', { count }) }
}
