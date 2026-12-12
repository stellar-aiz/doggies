import type { UiText } from "@/lib/ui-message"
import { createContext, useContext } from "react"

import type { PostMeetingStepWarning } from "@/hooks/useListenSession"
import type { ChatMinutesOutcome } from "@/lib/app-log"
import type { ChatMinutesDay, ChatMinutesFetch } from "@/lib/doggies"

// 議事録化ジョブ（外部記録の取り込み #1294 / 未議事録の再議事録化 #1105）の共有 state 型（#1655）。
// どちらも wire が同一（post_meeting_started / minutes_written / post_meeting_failed）なので
// 1 つの型・1 つの provider に収める。実行そのものは MinutesJobProvider が projectDir 単位で
// 持ち、シェパードペインは購読して描画するだけ。hooks 層はデータ配布に徹する。

/**
 * 何を議事録化しているか。**再試行の対象をジョブ自身が持つ**のが要点で、右ツリーの 📎 選択
 * （Layout が持ち、プロジェクト切替で消える）に頼らない。切替を跨いで生き延びたジョブが
 * 失敗した場合、選択に頼ると復帰後に再試行できなくなる。
 */
export type MinutesJobTarget =
  | { kind: "import"; filePath: string }
  | { kind: "regenerate"; sessionTs: string }
  | { kind: "chat" }

type MinutesJobBase = {
  target: MinutesJobTarget
  /** 経過表示の基点（Date.now()）。Agent 一覧の稼働時間に使う。 */
  startedAt: number
  /** post-meeting の成果物ステップ（slack/pdf）が soft-fail した記録（#2204）。順不同で積む。 */
  warnings: PostMeetingStepWarning[]
  /** 議事録を作っている録音セッション ID（`post_meeting_started` の `session_ts`、#2544）。
   *  取り込みは CLI が取り込み時に決めるので、post-meeting が始まるまでは無い。 */
  sessionTs?: string | null
}

/** 実行中 / 失敗した議事録化ジョブ 1 本。成功したジョブは results へ移り、ここからは消える。 */
export type MinutesJob =
  | (MinutesJobBase & { status: "running" })
  | (MinutesJobBase & { status: "failed"; error: UiText })

/** 生成された議事録。中央プレビューに載せるのに要る最小限だけを運ぶ。 */
export type GeneratedMinutes = { name: string; relPath: string }

/**
 * チャットから議事録を作る実行 1 回の進み具合と結果（#164）。日ごとに複数できるので、議事録が 1 つの前提の
 * `results` とは別に持つ。動いている間は `jobs` にも種類 `chat` のジョブがあり、終わると `end` が入る。
 */
export type ChatMinutesRun = {
  startedAt: number
  fetches: ChatMinutesFetch[]
  /** 議事録を作る日。取り込みが終わるまでは null。 */
  pending: string[] | null
  /** 読めずに飛ばした取り込みの回の数。 */
  skippedRuns: number
  days: ChatMinutesDay[]
  /** error は、日ごと・connector ごとの失敗では言い表せない理由だけ。 */
  end: { outcome: ChatMinutesOutcome; error: UiText | null } | null
}

export type StartMinutesJobOptions = {
  repoRoot: string
  projectDir: string
  target: MinutesJobTarget
}

export type MinutesJobContextType = {
  /** 実行中 / 失敗したジョブ（projectDir → ジョブ）。1 プロジェクトにつき高々 1 本。 */
  jobs: Record<string, MinutesJob>
  /** 生成済み議事録（projectDir → { minutes, version }）。version は単調増加の世代印で、
   *  ペインが「まだ中央へ載せていない生成結果」を判定するために使う（#1084 の results と同型）。
   *  warnings は完了直前までにジョブが積んでいた成果物ステップの soft-fail（#2204）。 */
  results: Record<string, { minutes: GeneratedMinutes; version: number; warnings: PostMeetingStepWarning[]; sessionTs?: string | null }>
  /** チャットの議事録の直近の実行（projectDir → 実行）。閉じる（dismiss）まで残る。 */
  chats: Record<string, ChatMinutesRun>
  start: (options: StartMinutesJobOptions) => void
  /** 実行中ジョブを明示停止して畳む（進捗ビューの停止ボタン）。停止手段はこれだけ。 */
  cancel: (projectDir: string) => void
  /** 読み終えた表示を畳む。import は失敗したジョブ、chat は終わった結果だけを消す。実行中には効かない。 */
  dismiss: (projectDir: string, view: "import" | "chat") => void
}

// MinutesJobProvider は minutes-job-provider.tsx に分離（コンポーネントと非コンポーネントの
// 混在 export を避ける。listen-session-provider / useListenSession と同じ規約）。
export const MinutesJobContext = createContext<MinutesJobContextType | null>(null)

export function useMinutesJob() {
  const context = useContext(MinutesJobContext)
  if (!context) {
    throw new Error("useMinutesJob must be used within MinutesJobProvider")
  }
  return context
}
