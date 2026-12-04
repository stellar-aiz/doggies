import { translate as uiT } from "@/lib/i18n"
import type { HuskyRetry } from "@/lib/husky-jobs"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useState } from "react"

// 実行中ターンの liveness 表示（#1036）。スピナー行に最新の tool 活動 1 行と経過秒を
// ライブ更新し、長時間ターン（数分）でも作業中とフリーズを区別できるようにする。
// 経過秒は wire に依存しない desktop ローカルタイマー（1 秒間隔）で刻む——tool イベントの
// 合間（モデルがテキスト生成中の 30〜60 秒の無音）でも秒が動き続けることが肝。
// ai-agent-panel などのチャット表示が共有する。
// offline（#3103）は OS がオフラインと判定している間だけ立つ。秒は刻み続けるが、作業中に
// 見せない（● を止め、activity の行を回線断の文言に替える）。渡すかは呼び出し側が決める。
// retry（#3103）は provider が再試行中だという知らせ。provider は動いているので ● は止めず、
// activity の行を再試行の文言に替える。回線を疑うのは原因が応答なし・接続のときだけ。
// offline と重なったら offline を出す。
const NETWORK_CAUSES = new Set(["no_response", "connection"])

function retryText(retry: HuskyRetry): string {
  const count = retry.attempt != null && retry.maxAttempts != null
    ? uiT("応答を待っています・再試行中（{{value0}}/{{value1}}）。", { value0: retry.attempt, value1: retry.maxAttempts })
    : uiT("応答を待っています・再試行中。")
  return NETWORK_CAUSES.has(retry.cause ?? "") ? uiT("{{value0}}ネットワークを確認してください。", { value0: count }) : count
}

export function ThinkingIndicator({ activity, startedAt, offline = false, retry }: { activity?: string; startedAt?: number; offline?: boolean; retry?: HuskyRetry }) {
  useUiTranslation()
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (startedAt == null) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [startedAt])
  const elapsed = startedAt != null ? Math.max(0, Math.floor((now - startedAt) / 1000)) : null
  const mmss = elapsed != null ? `${Math.floor(elapsed / 60)}:${String(elapsed % 60).padStart(2, "0")}` : null
  const bounce = offline ? "" : "animate-bounce"
  const notice = offline ? uiT("ネットワーク接続が切れています。復旧を待っています") : retry ? retryText(retry) : null
  return (
    <div className="fade-in animate-in flex items-baseline gap-2 px-2">
      <span className={`inline-flex shrink-0 gap-1 ${offline ? "text-muted-foreground" : "text-foreground"}`}>
        <span className={bounce}>●</span>
        <span className={`${bounce} [animation-delay:0.15s]`}>●</span>
        <span className={`${bounce} [animation-delay:0.3s]`}>●</span>
      </span>
      {(notice || activity || mmss) && (
        <span className="flex min-w-0 items-baseline gap-1 text-xs text-muted-foreground">
          {notice
            ? <span role="status">{notice}</span>
            : activity && <span className="truncate">🔧 {activity}</span>}
          {mmss && <span className="shrink-0">{uiT("（経過 {{time}}）", { time: mmss })}</span>}
        </span>
      )}
    </div>
  )
}
