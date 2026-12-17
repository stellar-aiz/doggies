import { createContext, useContext, useEffect } from 'react'
import { translate as uiT } from '@/lib/i18n'
import type { DobermanConversation, DobermanHistory, DobermanKeyContextSize, DobermanSavedTurn, DobermanPatrolRun, DobermanProposalCheck, DobermanProposalDismiss, DobermanWaiting } from '@/lib/doberman'
import type { DobermanOverviewView } from '@/hooks/use-doberman-view'
import type { DobermanJob } from '@/lib/doberman-jobs'
/**
 * 案件の 1 回の整備（`patrol --auto`・`--all`、#3489）。本体だけでなく、今回の提案の判定と裏で起動した更新案・整理の
 * 会話の最初のターンがすべて終わるまで続き、終わったら消える（#257。「作業」の一覧では終了の行に移る）。時期の問い合わせ
 * だけの間は出さない。manual は利用者が「今すぐ整備する」で始めた手動の実行（#226。手動の整備はこれだけ、#236）。
 * 自動と同じく案件ごとに 1 本で、ほかの整備と重ねない。
 */
export type DobermanAutoPatrolJob = { status: 'running' | 'stopping'; startedAt: number; manual?: boolean }
/**
 * 手動の整備を受け付けなかった理由（#257）。checking は到達時の時期の問い合わせ中、running は同じ案件の整備の途中。
 * retry はもう一度押せる時点で、どれも今の整備が終わった後。画面は押す前から同じ理由で止める（#260）。
 */
export type DobermanManualRejection = { reason: 'checking' | 'running'; retry: 'after_finish' }
export type DobermanManualStart = { accepted: true } | ({ accepted: false } & DobermanManualRejection)
/**
 * 案件の直近の一括整備（#235）。整備欄はこれだけで結果を描き、件数の数え直しには依らない。
 * run は台帳の `last`（案件を開いたときの判定）か終了の知らせの記録で、どちらも同じ形（#233）。null は記録を確認できない
 * （台帳なし・読めない。未実行とは断定しない）、undefined はまだ受け取っていない。failed は問い合わせ自体の失敗で、既知の
 * run は残す。ended は今回の実行が終わりの記録なしで終わったこと（利用者の停止・起動の失敗）で、そのときは前回の run を
 * 今回の結果として見せないよう run を持たない。停止の recorded は CLI の `--stopped` の答え（記録できたか）、error はその失敗。
 * checking は到達時の問い合わせの答えを待っていること、external は別のプロセスが整備中だと CLI が答えたこと（#260。この
 * 画面からは終わりを知れない）。どちらも次の問い合わせ・整備の答えで置き換わる。
 * 持つのは本体の結果だけで、更新案・整理案の終わり方は proposalStatus・tidyStatus が持つ（#260）。ended は案件を開き直しても
 * 残し、その本体の開始（startedAt）以降に始まった記録が台帳に載ったら、その記録に替える。
 */
export type DobermanLastPatrol = {
  checking?: true
  external?: true
  run?: DobermanPatrolRun | null
  failed?: string
  ended?: { startedAt: number } & ({ status: 'stopped'; recorded: boolean | 'error' } | { status: 'failed'; error: string })
}
export type DobermanProposalStatus =
  | { status: DobermanProposalCheck }
  | { status: 'reply_pending'; chatKey: string; consent: DobermanWaiting['consent']; revision?: string | null }
/** 整理案を作れずに終わった理由。 */
export type DobermanTidyEnd = 'failed' | 'stopped'
/**
 * 裏で作る整理の提案（#3735）。checking は作成中、proposed は出し終えて返事を待っている。failed・stopped は作れずに終わった
 * こと（#260）で、次の判定が成功するまで残る。
 */
export type DobermanTidyStatus = { status: 'checking' | DobermanTidyEnd } | { status: 'proposed'; chatKey: string; consent: DobermanWaiting['consent'] }
export type DobermanPendingRequest = {
  kind: DobermanWaiting['kind']
  chatKey: string
  consent: DobermanWaiting['consent']
}

/** 整備の欄から開いて返事ができる依頼を、表示順で返す（Issue #121）。 */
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
  /**
   * 案件ごとの整備欄の読み取り（`doberman overview`、#237）。目次・整理ルール・対象フォルダの有無で、未整備の件数は無い。
   * 表示のために資料を数え直さない。
   */
  overviews: Record<string, DobermanOverviewView>
  /**
   * 案件ごとの基本文脈の字数（#224）。整備欄の読み取りと開いたときの判定のうち、後に始まった方の値（#237。古い応答は
   * 採らない）。
   */
  keyContexts: Partial<Record<string, DobermanKeyContextSize>>
  proposalStatus: Partial<Record<string, DobermanProposalStatus>>
  tidyStatus: Partial<Record<string, DobermanTidyStatus>>
  /** 裏で生成中の会話（更新案・整理）の鍵。最初のターンが終わるまで持つ（#257）。 */
  generating: Record<string, { proposal?: string; tidy?: string }>
  /** 更新案の見送りを処理中の案件（#260。カードと会話の両方が読む）。 */
  dismissing: Record<string, boolean>
  /**
   * 案件の会話一覧を取る（#189）。取得中なら何もしない。`first`（パネルを表示した）は取得済みの一覧を使い回し、
   * 未取得・失敗だけのときに取る。`retry`（再試行）と `unlisted`（一覧に無い終了済みの会話を選んだ）は取り直す。
   */
  refreshHistory: (projectDir: string, reason?: HistoryRefreshReason) => void
  /** 整備欄を読み直す（#237）。重ねて頼まれても毎回起動し、最後に頼んだ分の応答だけを採る。 */
  refreshOverview: (projectDir: string) => void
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
  /**
   * projectDir → 自動整備の実行（#3489）。プロジェクトに到達したら CLI に時期を尋ね、時期なら起動する。寿命は provider が
   * 持ち、プロジェクトやタブを離れても止めない。動いている間は同じプロジェクトの手動の整備を始めない。
   */
  autoPatrols: Record<string, DobermanAutoPatrolJob>
  /**
   * 今回の整備を 1 回で止める（#257）。本体・生成中の会話を止め、問い合わせ・判定は答えを待って後続を起動しない。止めた
   * 処理がすべて終わるまで autoPatrols は stopping で残る。返事待ち・返信後の整理・通常の会話は止めない。
   */
  stopAutoPatrol: (projectDir: string) => void
  /**
   * 「今すぐ整備する」（#226）。同じ案件の整備（時期の問い合わせ中を含む）が終わっていなければ受け付けず、理由を返す
   * （予約しない、#257）。止めるのは stopAutoPatrol。
   */
  startManualPatrol: (projectDir: string) => DobermanManualStart
  /**
   * 「提案を確認する」（Issue #315）。基本文脈の更新・整理の提案が要るかを 1 回判定し、要れば裏で作る。資料の整備は
   * 起動せず、整備の 1 回にも含めない（stopAutoPatrol では止まらない）。判定の途中・生成中なら何もしない（予約しない）。
   */
  startProposalCheck: (projectDir: string) => void
  /**
   * projectDir → 直近の一括整備（#235）。到達時の判定（`patrol --due` の last）と一括整備の終わりから得る。判定は同じ
   * 案件の整備の 1 回目の処理なので（#257）、後から届いた判定の答えが新しい記録を戻すことはない。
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
