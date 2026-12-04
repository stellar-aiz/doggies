import type { UiMessage } from "@/lib/ui-message"
import { createContext, useContext } from "react"

// 議事録メンテ（`shepherd correct`、#1277）の会話状態の共有型。
//
// 実行そのものは MinutesCorrectChatProvider が「会話」単位で持つ。ペイン
// （shepherd-pane.tsx）とチャット（minutes-correct-chat.tsx）はこれを購読して描画するだけで、
// 議事録を閉じても・別の議事録を開いても・プロジェクトを切り替えても・会議を始めても
// 走行中ターンは生き続ける（ListenSessionProvider #1212 / MinutesJobProvider #1655 /
// DobermanChatProvider #1947 と同じ規約: hooks 層はデータ配布に徹する）。
//
// #1999 以前は component のローカル state + effect cleanup で寿命を持っていたため、
// ← 戻る・録音を開く・プロジェクト切替・会議開始のいずれでも走行中ターンが SIGKILL されて
// いた（#1659 と同じ実害）。architecture-contract.test.ts の LIFETIME_EXEMPTIONS に
// 「意図的な免除」として登録されていたが、その前提（中断の痕跡は必ず残る）が
// 成立していなかった。

/** 会話の identity。`chatKey` は「その議事録を開いた時点の相対パス」で、リネーム（#1463）
 * では変わらない（会話を畳まないため）。CLI 側の `--conversation-key` と同じ値である。 */
export type MinutesCorrectKey = { projectDir: string; chatKey: string }

/** 会話の一意キー（provider の Record のキー）。 */
export const conversationId = ({ projectDir, chatKey }: MinutesCorrectKey) => `${projectDir}::${chatKey}`

/** 1 ターン（送信した依頼と、返ってきた応答）。応答が未着なら reply は undefined。
 * changed: Python 側が撮ったターン前後の対象議事録の FS 差分（`minutes_changed`、#1382）。
 * true=更新 / false=変更なし / null=判定不能 / undefined=未完了またはエラー。
 * isError: reply がエラー表示（formatTurnErrorMessage）かどうか（#1744）。立っている間は
 * 描画側がログフォルダを開くボタン（TurnErrorNotice）を出す。 */
export type MinutesCorrectTurn = {
  id: string
  prompt: string
  reply?: string
  changed?: boolean | null
  uiMessage?: UiMessage; isError?: boolean
}

/** 1 会話ぶんの議事録メンテ。議事録を閉じても・プロジェクトを離れても保持される。 */
export type MinutesCorrectChat = {
  /** この会話が編集している議事録の**現在の**相対パス。リネームで動く（#1463）。
   * ペインの表示パスはここから追随させる（ターンがアンマウント中に完了しても迷子にならない）。 */
  minutesRelPath: string
  turns: MinutesCorrectTurn[]
  /** 次のターンが `--resume` する Claude session。 */
  sessionId?: string
  /** 会話のセッションタイトル（`session_titled`、#1963）。correct は CLI が決定論で流す。 */
  title?: string
  thinking: boolean
  /** 実行中ターンの最新 tool 活動（表示側が 🔧 を付ける）。 */
  activity?: string
  /** 経過表示の基点（Date.now()）。実行中のみ入る。 */
  turnStartedAt?: number
  /** 議事録を書き換えたターンの世代。ペインは版が上がったら本文を読み直す（#1919 の
   * 「本文の所有者は useProjectFile」を保つため、読み直しの合図だけを配る）。 */
  updatedVersion: number
}

export type MinutesCorrectChatContextType = {
  /** 会話ごとの状態（conversationId → 会話）。未着手の会話は undefined。 */
  chats: Record<string, MinutesCorrectChat>
  /** 1 ターン送る。`minutesRelPath` と `resumeSessionId` は購読側が会話（`chats[id]`）から
   * 渡す（DobermanChatProvider と同じ形）。**呼び出し側が `chat.minutesRelPath` を渡す**ので、
   * リネームを挟んだ 2 ターン目も新パスへ向く（ペインの選択が古くても迷子にならない）。 */
  send: (
    options: MinutesCorrectKey & { minutesRelPath: string; prompt: string; resumeSessionId?: string }
  ) => void
  /** 走行中ターンを明示停止する（停止ボタン）。停止手段はこれだけ。 */
  cancel: (key: MinutesCorrectKey) => void
  /** 議事録が `from` から `to` へ移ったと分かったとき、会話の現在パスを寄せる（#3636）。走行中・別のパスなら何もしない。 */
  relocate: (key: MinutesCorrectKey, from: string, to: string) => void
}

// MinutesCorrectChatProvider は minutes-correct-chat-provider.tsx に分離（コンポーネントと
// 非コンポーネントの混在 export を避ける。listen-session-provider / useListenSession と同じ規約）。
export const MinutesCorrectChatContext = createContext<MinutesCorrectChatContextType | null>(null)

export function useMinutesCorrectChat() {
  const context = useContext(MinutesCorrectChatContext)
  if (!context) {
    throw new Error("useMinutesCorrectChat must be used within MinutesCorrectChatProvider")
  }
  return context
}
