import { createContext, useContext } from "react"
import type { UiText } from "@/lib/ui-message"
import type { Mention, MentionAction } from "@/lib/husky-mentions"

/** 見回りの状態。`blocked` は利用者が直すまで再開しない、`retrying` は間隔を延ばして続ける。 */
export type MentionWatch =
  | { state: "watching" }
  | { state: "stopped" }
  | { state: "blocked"; message: UiText }
  | { state: "retrying"; message: UiText }

/** 案件 1 つぶんのメンション。 */
export type ProjectMentions = {
  /** null は、この案件で見るものが無い（メンションを受け取れる connector が無いか、チャットの設定をしていない）。 */
  watch: MentionWatch | null
  mentions: Mention[]
  /** 送る・片付けるが行われなかった理由（メンションの id ごと）。 */
  errors: Record<string, UiText>
  /** 下書きを作っている間だけ、始めた時刻。 */
  answeringSince: number | null
}

export type HuskyMentionsContextType = {
  projects: Record<string, ProjectMentions>
  /** 案件を開いた。起動してから一度でも開いた案件を見に行く。直した設定で試し直す合図も兼ねる。 */
  open: (projectDir: string) => void
  /** チャットの設定を保存した。設定が足りなくて止まっている案件と、connector が無かった案件を確かめ直す。 */
  settingsSaved: () => void
  /** 止める・再開する。この端末の案件ごとに覚える。 */
  setStopped: (projectDir: string, stopped: boolean) => void
  /** 間隔を待たずに、もう一度見に行く。 */
  retry: (projectDir: string) => void
  act: (projectDir: string, mention: Mention, action: MentionAction, text: string) => void
}

// provider は husky-mentions-provider.tsx に分離（コンポーネントと非コンポーネントの混在 export を避ける）。
export const HuskyMentionsContext = createContext<HuskyMentionsContextType | null>(null)

/** provider の外（隔離したテスト）では null。メンションは Husky の画面の必須の機能ではない。 */
export const useHuskyMentions = () => useContext(HuskyMentionsContext)
