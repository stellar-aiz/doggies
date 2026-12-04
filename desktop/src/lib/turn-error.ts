import { diagnosticUiMessage, errorUiMessage, uiMessage, type UiMessage } from "@/lib/ui-message"
// doggies CLI の対話コマンドが失敗したときの表示文言。
// RunLog（プロジェクトの `.doggies/logs/`）には claude-debug.log / claude-stderr.log 等の
// 診断ログが常に残るため、エラーメッセージ本文だけでは原因を追えなくても、その場所さえ
// 伝われば開発者への共有導線になる。フォルダを開くボタンは呼び出し側が
// `turn-error-notice.tsx::TurnErrorNotice` で本文と併せて描く（#1744）。

export function formatTurnErrorMessage(message: string): string {
  return diagnosticUiMessage(turnErrorUiMessage(message))
}

export function turnErrorUiMessage(error: unknown): UiMessage {
  const detail = errorUiMessage(error)
  const message = uiMessage("エラーが発生しました: {{value0}}\n\nこのエラーが解決しない場合は、下のボタンでログフォルダを開いて開発者に共有してください。")
  return typeof detail === "string" ? { ...message, values: { value0: detail } }
    : { ...message, messages: { value0: detail } }
}
