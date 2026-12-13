import { createContext, useContext } from 'react'
import { translate as uiT } from '@/lib/i18n'
import type { DobermanConversation, DobermanHistory, DobermanMinutesStatus, DobermanSavedTurn, DobermanPatrolLimit, DobermanPatrolResult, DobermanProposalCheck, DobermanProposalDismiss, DobermanSniffTarget, DobermanWaiting } from '@/lib/doberman'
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
/** 自動整備（`patrol --all`、#3489）の 1 実行。終わったら消える（「作業」の一覧では終了の行に移る）。 */
export type DobermanAutoPatrolJob = { status: 'running' | 'stopping'; startedAt: number }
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
   * `projectDir::chatKey` → 選んだ会話の保存済みの本文（#183）。一覧は本文を持たないので、会話を選んだときだけ読む。
   * stamp は読んだときの一覧のターン数と最後のターン（`savedTurnsStamp`）。
   */
  savedTurns: Record<string, { stamp: string; loading: boolean; turns?: DobermanSavedTurn[]; error?: string }>
  /** 一覧の 1 行の本文を読む。読んだときの印（`savedTurnsStamp`）を添えて持つ。 */
  loadSavedTurns: (projectDir: string, conversation: DobermanConversation) => void
  minutes: Record<string, DobermanMinutesStatus>
  proposalStatus: Partial<Record<string, DobermanProposalStatus>>
  tidyStatus: Partial<Record<string, DobermanTidyStatus>>
  refreshHistory: (projectDir: string) => void
  refreshMinutes: (projectDir: string) => void
  /**
   * 返事待ちの更新案を、会話を開かずに見送る（Issue #120）。表示していた案の版を渡し、終わったら台帳を読み直す。
   * 起動に失敗したら reject する。
   */
  dismissProposal: (projectDir: string) => Promise<DobermanProposalDismiss>
  select: (projectDir: string, key: string) => void
  newChat: (projectDir: string) => void
  setDraft: (key: string, text: string) => void
  /** onSent は入力欄の下書きを消すのと同じ時点（実際に送れたとき）に呼ぶ。添付の下書きを消すのに使う（#3357）。 */
  send: (projectDir: string, key: string, text: string, reviewMinutes?: boolean, preserveDraft?: boolean, onSent?: () => void, proposalRevision?: string) => Promise<boolean>
  resume: (projectDir: string, key: string) => Promise<boolean>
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
}
/** 保存済みの本文の鍵。案件ごとに分け、別の案件の同じ鍵と混ざらないようにする（#183）。 */
export function savedTurnsKey(projectDir: string, chatKey: string) {
  return `${projectDir}::${chatKey}`
}

/** 一覧の 1 行から、読込済みの本文がまだ新しいかを見分ける印（ターン数と最後のターン、#183）。 */
export function savedTurnsStamp(conversation: Pick<DobermanConversation, 'turn_count' | 'last_run_id'>) {
  return `${conversation.turn_count}:${conversation.last_run_id}`
}

export const DobermanChatContext = createContext<DobermanChatContextType | null>(null)
export function useDobermanChat() {
  const context = useContext(DobermanChatContext)
  if (!context) throw new Error('useDobermanChat must be used within DobermanChatProvider')
  return context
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
