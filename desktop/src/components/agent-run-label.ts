import { meetingOutcomeLabels, meetingStepLabels } from "@/hooks/meeting-status"
import { translate as uiT } from "@/lib/i18n"
import { AGENT_DOG } from "@/components/ai-agent/agents"
import type { AgentRun, AgentRunActivity } from "@/hooks/useAgentRuns"

// 作業 1 本の表示名の規則。左の「作業」一覧（agent-rail）と作業終了の OS 通知（#2605）が
// 同じ規則を読み、通知の文面と一覧の行が食い違わないようにする。detail 欠落時の
// フォールバックもここに置き、publisher には埋めない（publisher は事実だけを publish する）。

/** Adding an activity requires its UI label here, never in providers. */
const ACTIVITY_LABELS = {
  listening: "聞き取り中",
  stopping: meetingStepLabels.stopping,
  recording: meetingStepLabels.recording,
  "generating-minutes": meetingStepLabels.minutes,
  "importing-minutes": "外部の記録を議事録化中",
  "regenerating-minutes": "議事録を再生成中",
  "creating-meeting-extras": "会議後の成果物を作成中",
  "maintaining-context": "文脈をメンテ中",
  "correcting-minutes": "議事録を修正中",
  "preparing-meeting": "次回会議の準備中",
  "tidying-all": "自動で整備中",
} satisfies Record<AgentRunActivity, import("@/lib/ui-message").UiMessageKey>

export const detailLabel = (run: AgentRun) => {
  if (run.minutesOutcome) return uiT(meetingOutcomeLabels[run.minutesOutcome])
  if (run.transcriptionPercent !== undefined && run.status === "running")
    return uiT(meetingStepLabels.transcription) + (run.transcriptionPercent === null ? "" : " " + run.transcriptionPercent + "%")
  if (!run.detail && run.status !== "running" && run.activity === "generating-minutes") return uiT("議事録の生成")
  return run.detail ?? (run.activity ? uiT(ACTIVITY_LABELS[run.activity]) : undefined)
}

export const dogName = (run: AgentRun) => uiT(AGENT_DOG[run.agent])

/** 従来の一覧ラベル。detail 欠落時の主表示と、tooltip の補助表記に使う。 */
export const dogProject = (run: AgentRun) => `${dogName(run)}_${run.projectName}`

/** 主表示。detail（作業内容）が無い run は従来の `{犬名}_{プロジェクト名}` へ degrade する。 */
export function primaryLabel(run: AgentRun): string {
  return detailLabel(run) ?? dogProject(run)
}

/** 作業終了の OS 通知の文面。成否不明の場合もあるので「終了」と書き、成功を断定しない（#2531）。 */
export function completionCopy(run: AgentRun): { title: string; body: string } {
  return { title: primaryLabel(run), body: uiT("{{value0}} の作業が終了しました", { value0: run.projectName }) }
}
