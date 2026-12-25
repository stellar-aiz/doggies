import type { ListenSession } from "./useListenSession"

export type MeetingStatus = {
  step: "listening" | "stopping" | "recording" | "transcription" | "minutes" | "done"
  outcome?: "saved" | "partial" | "failed"
  failedIntervals: number
  transcriptionPercent?: number | null
}

export const meetingStepLabels = {
  stopping: "会議を終了中",
  recording: "録音を確定中",
  transcription: "文字起こし中",
  minutes: "議事録を生成中",
} as const

export const meetingOutcomeLabels = {
  saved: "議事録ができました",
  partial: "議事録を保存しました（一部未認識）",
  failed: "議事録化が完了しませんでした",
} as const

/** 保存を確認した後のエラーは詳細に残し、議事録の保存結果は変えない。 */
export function meetingStatus(session: Pick<ListenSession,
  "phase" | "stopRequested" | "postStep" | "postProgress" | "minutes" | "errorMsg"
>): MeetingStatus {
  const { phase, postStep, postProgress } = session
  const failedIntervals = postProgress?.failed ?? 0
  if (session.minutes) return { step: "done", outcome: failedIntervals ? "partial" : "saved", failedIntervals }
  if (phase === "failed" || session.errorMsg != null) {
    return { step: postStep ?? "done", outcome: "failed", failedIntervals }
  }
  if (phase === "live") return { step: session.stopRequested ? "stopping" : "listening", failedIntervals }
  if (postStep === "transcription") {
    const percent = postProgress && postProgress.total > 0
      ? Math.floor(100 * postProgress.done / postProgress.total) : null
    return { step: postStep, transcriptionPercent: percent, failedIntervals }
  }
  // 生成処理が終わっても、保存の通知を受け取るまでは成功としない。
  return { step: postStep === "minutes" || postStep === "done" ? "minutes" : "recording", failedIntervals }
}
