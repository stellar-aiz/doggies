import type { MeetingStatus } from "@/hooks/meeting-status"
import { translate as uiT } from "@/lib/i18n"

const meetingStepLabels = {
  listening: "聞き取り中",
  stopping: "会議を終了中",
  recording: "録音を確定中",
  transcription: "文字起こし中",
  minutes: "議事録を生成中",
  done: "議事録の生成",
} as const

const meetingOutcomeLabels = {
  saved: "議事録ができました",
  partial: "議事録を保存しました（一部未認識）",
  failed: "議事録化が完了しませんでした",
} as const

export function meetingStatusLabel({ step, outcome }: MeetingStatus): string {
  return uiT(outcome ? meetingOutcomeLabels[outcome] : meetingStepLabels[step])
}
