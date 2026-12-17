import { createContext, useContext } from "react"
import type { UiText } from "@/lib/ui-message"
import type { Mention, MentionAction } from "@/lib/react-mentions"

/**
 * 案件の watch の見え方。`busy` は同じ案件の watch がほかで動いている（空けば watch が自分で続ける）、`blocked` は設定を直すまで
 * 同じ結果、`retrying` は watch が間隔を延ばして続けている。`exited` は watch が予定外に終わった。`restarting` なら
 * 1 分後に 1 回だけ起動し直し、偽なら「再開」まで起動しない。
 */
export type MentionWatch =
  | { state: "watching" }
  | { state: "stopped" }
  | { state: "busy" }
  | { state: "blocked"; message: UiText }
  | { state: "retrying"; message: UiText }
  | { state: "exited"; restarting: boolean }

/** 案件 1 つぶんのメンション。 */
export type ProjectMentions = {
  /** null は、この案件で見るものが無い（メンションを受け取れる connector が無いか、チャットの設定をしていない）。 */
  watch: MentionWatch | null
  mentions: Mention[]
  /** 読めなかった connector がある（その connector のメンションは `mentions` に入っていない）。 */
  unreadable: boolean
  /** 送る・片付けるが行われなかった理由（メンションの id ごと）。 */
  errors: Record<string, UiText>
}

export type ReactMentionsContextType = {
  projects: Record<string, ProjectMentions>
  /** 即時返答（確かめずに送る）にしている案件。この端末の案件ごとに覚える。 */
  instant: readonly string[]
  setInstant: (projectDir: string, instant: boolean) => void
  /** 案件を開いた。起動してから一度でも開いた案件の watch を起動し、一覧を読み直す。 */
  open: (projectDir: string) => void
  /** 止める・再開する。この端末の案件ごとに覚える。再開は、続けて落ちて止まった watch の起動し直しも兼ねる。 */
  setStopped: (projectDir: string, stopped: boolean) => void
  act: (projectDir: string, mention: Mention, action: MentionAction, text: string) => void
}

// provider は react-mentions-provider.tsx に分離（コンポーネントと非コンポーネントの混在 export を避ける）。
export const ReactMentionsContext = createContext<ReactMentionsContextType | null>(null)

/** provider の外（隔離したテスト）では null。メンションは画面の必須の機能ではない。 */
export const useReactMentions = () => useContext(ReactMentionsContext)
