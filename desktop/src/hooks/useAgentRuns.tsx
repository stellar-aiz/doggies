import { createContext, useContext, useEffect, useId } from "react"
import type { MeetingStatus } from "./meeting-status"
import type { WorkspaceAgentKind } from "@/components/ai-agent/agents"

// 「いま誰がどこで走っているか」の共有 state 型（#1395）。犬ごとの実行ロジックは各ペインが
// ローカルに持ったままでよく、ここへ運ぶのは「稼働している事実」だけ。
//
// AgentKind は components/ai-agent/agents.ts が犬定義の唯一のソースなので、union を複製せず
// 型だけを取り込む（実行時依存は持たない）。

/** エージェント 1 本の状態。終了は「終わったが未確認」を意味し、「終了」ボタンで消える（#1400 / #1634）。 */
export type AgentRunStatus = "running" | "finished" | "failed"

/** Work facts, independent of UI language. The rail owns their display labels. */
export type AgentRunActivity = "listening" | "stopping" | "recording" | "generating-minutes" |
  "importing-minutes" | "regenerating-minutes" | "maintaining-context" |
  "correcting-minutes" | "preparing-meeting" | "creating-meeting-extras" | "tidying-all"

/** A run's destination is a UI identity, independent of its display label and ledger id. */
export type AgentRunTarget =
  | { kind: "thread"; chatId: string }
  | { kind: "minutes-correction"; chatKey: string }
  /** Successful generation records the original document path, also its correction conversation key. */
  | { kind: "meeting"; meetingId: string; minutesRelPath?: string }
  /** The dog's home screen (the run's agent decides which dog). Doberman's patrol rows use it (#3435). */
  | { kind: "home" }

/** 稼働中 / 終了したエージェント 1 本。表示側は供給元（導出 / 登録）を知らない。 */
export type AgentRun = {
  /** 一意キー。`${projectPath}::${agent}::${kind}` で組む（同一プロジェクト・同一犬の複数実行が衝突しない）。 */
  id: string
  projectPath: string
  /** レジストリ上のプロジェクト名。provider が projectPath から解決して埋める。 */
  projectName: string
  /** 内蔵の犬。 */
  agent: WorkspaceAgentKind
  /**
   * 会話タイトル＝「何の作業か」（#1963）。継続対話の犬は LLM 要約（husky chat / doberman
   * reframe）または決定論（shepherd correct: 対象議事録名）のタイトルを載せ、届かない間・届かない
   * 犬は activity の事実を載せる。固定文言への変換は表示側が行う。
   * 現行の agent-rail はツールチップに出す（主表示化は #1926）。
   */
  detail?: string
  /** Fallback activity when no external chat title has arrived. */
  activity?: AgentRunActivity
  transcriptionPercent?: number | null
  minutesOutcome?: MeetingStatus["outcome"]
  /** 経過表示の基点（Date.now()）。不明な実行は 0。 */
  startedAt: number
  /** The view to open. Omitted for work whose destination is its dog tab. */
  target?: AgentRunTarget
  /**
   * 利用者が依頼せずに始まった自動整備（ドーベルマン `patrol --auto`）。手動の整備（「今すぐ整備する」）は持たない。
   * 作業一覧は案件ではなく「自動整備」の見出しにまとめる（Issue #369）。
   */
  automatic?: true
  /** 稼働中か、終了して未確認か。provider が live 集合との差分から決める（#1400）。 */
  status: AgentRunStatus
  /** 終了を観測した時刻（Date.now()）。status が finished または failed のときだけ入る。 */
  finishedAt?: number
}

/**
 * 登録側が渡す run。projectName は provider がレジストリから解決し、status / finishedAt は
 * provider が live 集合との差分で決めるので、いずれも登録側には持たせない（登録側は
 * 「走っている事実」だけを publish する）。
 */
export type AgentRunInput = Omit<AgentRun, "projectName" | "status" | "finishedAt">

export type AgentRunsContextType = {
  /** エージェント一覧（稼働中を開始の古い順 → 終了を新しい順）。 */
  runs: AgentRun[]
  /** 登録元 1 件ぶんの run 集合を差し替える。useRegisterAgentRuns が呼ぶ。 */
  publish: (source: string, runs: AgentRunInput[]) => void
  /** 登録元ごと取り下げる（アンマウント時）。 */
  retract: (source: string) => void
  /**
   * 終了した run をユーザーが確認済みとして一覧から外す（#1400）。稼働中の run には効かない。
   * 呼ぶのは終了行の「終了」ボタンだけで、行クリック（遷移）では呼ばれない（#1634）。
   */
  dismiss: (id: string) => void
}

// AgentRunsProvider は agent-runs-provider.tsx に分離（コンポーネントと非コンポーネントの
// 混在 export を避ける。listen-session-provider / useListenSession と同じ規約）。
export const AgentRunsContext = createContext<AgentRunsContextType | null>(null)

// provider の外で useRegisterAgentRuns が呼ばれたときの受け皿（下記コメント参照）。
const NO_REGISTRY: Pick<AgentRunsContextType, "publish" | "retract"> = { publish: () => {}, retract: () => {} }

// 「いま誰がどこで走っているか」に加えて、#1400 で「終わったが未確認」も同じ一覧に載る。
// 終了は live 集合から run が消えたことでしか観測できず、それを見られるのは差分を取れる
// provider だけなので、保持責務も provider に置く（登録側は無改造のまま）。

export function useAgentRuns() {
  const context = useContext(AgentRunsContext)
  if (!context) {
    throw new Error("useAgentRuns must be used within AgentRunsProvider")
  }
  return context
}

/**
 * ローカル state で実行を持つコンポーネントが「走っている事実」を publish する（#1395）。
 *
 * 単数ではなく集合を受けるのは、1 コンポーネントが複数の実行を同時に抱えうるため
 * （AiAgentPanel は全プロジェクト × 全会話の thinking を持つ）。hook をループで
 * 呼ぶことはできないので、呼び出し側が「いま走っている全部」を宣言的に渡す形にする。
 *
 * 登録元は useId() で識別し、アンマウント時に cleanup が source ごと取り下げる。これにより
 * 幽霊エントリ（実行が終わった／画面が消えたのに一覧へ残る）が構造的に発生しない。
 */
export function useRegisterAgentRuns(runs: AgentRunInput[]) {
  // publish は副次的な発信であって、そのコンポーネントの機能ではない。provider の外
  // （単体テストや隔離レンダリング）では no-op に畳み、犬のペインが registry の存在に
  // 依存しないようにする。読み手（useAgentRuns）は逆に throw して配線漏れを即座に露呈させる。
  const context = useContext(AgentRunsContext)
  const { publish, retract } = context ?? NO_REGISTRY
  const source = useId()
  // 配列 identity は毎レンダー変わるため、中身の署名で effect の再実行を決める。
  const signature = JSON.stringify(runs)
  useEffect(() => {
    publish(source, JSON.parse(signature) as AgentRunInput[])
    return () => retract(source)
  }, [publish, retract, source, signature])
}
