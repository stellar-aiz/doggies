import { createContext, useContext } from "react"

import type { PostMeetingStepWarning } from "@/hooks/useListenSession"
import type { PostMeetingExtraStep } from "@/lib/shepherd"

// 会議後に作るもの（PDF 版・会議の図解）の選択と、議事録のあとに作る処理の共有 state 型（#2544）。
// 選択は会議の終わり（議事録の作り直し・録音の取り込みの開始時も）に出し、議事録ができた時点で
// 決める。既定のままなら操作は要らない（何もしなければチェックした項目を作る）。× で閉じたら作らない。
// 実行そのものは PostMeetingExtrasProvider が projectDir 単位で持ち、シェパードペインは描画するだけ。

/** 選択を出した経路。applog と表示文言の出し分けに使う。 */
export type PostMeetingExtrasSource = "meeting" | "regenerate" | "import"

/** 1 項目の進み具合。 */
export type PostMeetingExtraProgress = "pending" | "running" | "written" | "failed"

type Base = {
  /** 議事録を作っている録音セッション ID。選択と議事録の結果を結び付ける鍵。 */
  sessionTs: string
  source: PostMeetingExtrasSource
}

export type PostMeetingExtras =
  /** 選択中。catalog は CLI から読んだ項目（読み込み中は null）。touched はチェックを変えたか。 */
  | (Base & {
      phase: "selecting"
      catalog: PostMeetingExtraStep[] | null
      catalogFailed: boolean
      checked: string[]
      touched: boolean
    })
  /** 「実行」で確定済み。議事録ができたら steps を作る。 */
  | (Base & { phase: "queued"; catalog: PostMeetingExtraStep[]; steps: string[] })
  /** 作成中 / 作り終えた。warnings は失敗した項目（#2204 の表示に揃える）。 */
  | (Base & {
      phase: "running" | "finished"
      catalog: PostMeetingExtraStep[]
      steps: string[]
      progress: Record<string, PostMeetingExtraProgress>
      warnings: PostMeetingStepWarning[]
      startedAt: number
    })
  /** 作らなかった（議事録ができなかった・項目を読めなかった・別の作成が動いていた）。 */
  | (Base & { phase: "skipped"; reason: "minutes_not_written" | "catalog_unavailable" | "busy" })

export type PostMeetingExtrasContextType = {
  /** projectDir → そのプロジェクトの選択 / 作成。1 プロジェクトにつき高々 1 つ。 */
  extras: Record<string, PostMeetingExtras>
  toggle: (projectDir: string, step: string) => void
  /** 「実行」。その時点のチェックで確定する（議事録ができたら作る）。 */
  confirm: (projectDir: string) => void
  /** ×。選択中なら作らない（中止）。作り終えた / 作らなかった表示なら畳む。作成中には効かない。 */
  dismiss: (projectDir: string) => void
}

// PostMeetingExtrasProvider は post-meeting-extras-provider.tsx に分離（listen-session-provider /
// useListenSession と同じ規約）。
export const PostMeetingExtrasContext = createContext<PostMeetingExtrasContextType | null>(null)

export function usePostMeetingExtras() {
  const context = useContext(PostMeetingExtrasContext)
  if (!context) {
    throw new Error("usePostMeetingExtras must be used within PostMeetingExtrasProvider")
  }
  return context
}
