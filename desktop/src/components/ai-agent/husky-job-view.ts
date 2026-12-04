// リロードをまたいで「この job の結果をどこへ返すか」を運ぶメモ（#2121）。
//
// ハスキーの実行中プロセスはアプリプロセスの registry が持つが、registry はそれが画面上の
// どの会話・どのターンかを知らない（知るべきでもない。Rust 側は `view` を不透明値として
// 往復させるだけ）。リロードで renderer の state は全部消えるので、**実行中ターンを画面へ
// 描き直すのに要るものはすべてここに入れる**。
//
// 入れないもの: continuation token（`chat_key` / Claude chat id）。会話の identity と
// 継続権限は Python 側（#1928）が正本で、ここへ写しを置くと 2 つ目の正本になる。
// registry が知っている会話の鍵は snapshot 側から来るので、この型は持たない。

import type { ResponseBlock } from "./response-blocks"

export type HuskyJobView = {
  /** 起動時の Chat.id。復元会話の行キーと、停止ボタンの runKey に使う。 */
  chatId: string
  /** 起動時の Turn.id。応答をこのターンへ追記する。 */
  turnId: string
  /** 起動時の会話行名。`chat_titled` が届けば上書きされる。 */
  title: string
  /** 画面に出す依頼文。CLI へ渡した「対象パス:」付きの本文ではなくユーザーの入力そのもの。 */
  text: string
  /** 添付として同梱したパス（発話バブルのチップ）。 */
  attachments?: string[]
  /** ターン開始時刻（epoch ms）。経過秒表示の起点。 */
  startedAt: number
  /** ルーチンの作成の完了時カード（#1149）。無ければ応答本文を Markdown で描画する。 */
  completionBlock?: ResponseBlock
}

const str = (value: unknown): string | undefined =>
  typeof value === "string" && value.trim() ? value : undefined

/**
 * registry から返ってきた不透明値を `HuskyJobView` として読む。
 *
 * 中身はアプリプロセスのメモリを往復しただけの自分の書き込みだが、**版が違うアプリが同じ
 * registry を見ることはないという保証は無い**（開発中の入れ替え・将来の形式変更）。宛先が
 * 壊れていたら会話の別の場所へ応答を挿してしまうので、必須項目が揃わなければ復元しない。
 */
export function parseHuskyJobView(value: unknown): HuskyJobView | null {
  if (typeof value !== "object" || value === null) return null
  const raw = value as Record<string, unknown>
  const chatId = str(raw.chatId)
  const turnId = str(raw.turnId)
  if (!chatId || !turnId) return null
  const attachments = Array.isArray(raw.attachments)
    ? raw.attachments.filter((p): p is string => typeof p === "string" && !!p.trim())
    : undefined
  return {
    chatId,
    turnId,
    title: str(raw.title) ?? "新しいチャット",
    text: typeof raw.text === "string" ? raw.text : "",
    attachments: attachments && attachments.length > 0 ? attachments : undefined,
    startedAt: typeof raw.startedAt === "number" && Number.isFinite(raw.startedAt) ? raw.startedAt : Date.now(),
    // 完了時カードは種別レジストリ（response-blocks）が描く。ここでは形だけ確かめて通す。
    completionBlock:
      typeof raw.completionBlock === "object" &&
      raw.completionBlock !== null &&
      typeof (raw.completionBlock as { type?: unknown }).type === "string"
        ? (raw.completionBlock as ResponseBlock)
        : undefined,
  }
}
