import type { Launch } from "@/components/ai-agent/launch-state"

// 自由入力欄（composer）の見せ方を決める純関数（#1925）。
//
// 判定材料は「いまプリセット由来のターンのどこにいるか」だけで、スキルごとの属性は一切見ない
// （スキルが増えても判定は増えない）。時相の式を JSX から追い出し、silent / 即時実行 ×
// 正常終了 / 確認質問 / 失敗 / 停止 の組み合わせを実 DOM 抜きで表として回せるようにする。

/** 自由入力欄の見せ方。 */
export type ComposerMode =
  // 通常のチャット入力。送信・停止はこの入力欄の中のボタンで行う。
  | "chat"
  // 入力欄を畳み「生成を停止」だけを出す（プリセット由来のターンの実行中）。
  | "stop-only"
  // 入力欄も停止ボタンも出さない（専用ランチャーで必要事項を入力する局面）。
  | "hidden"

// 局面だけを見る。会話の他のフィールド（thinking 等）は判定に使わない。
type LaunchState = { launch?: Launch } | undefined

/** 自由入力欄の見せ方。プリセット由来でない会話は常に通常のチャット入力。 */
export function composerMode(chat: LaunchState): ComposerMode {
  if (!chat?.launch) return "chat"
  return chat.launch.phase === "running" ? "stop-only" : "hidden"
}

/**
 * 実行前（＝取りやめられる）局面か。
 * 「戻る」を出す条件であり、開いたランチャーカードへフォーカスを移す条件でもある。
 */
export function isPreparingLaunch(chat: LaunchState): boolean {
  return chat?.launch?.phase === "composing"
}
