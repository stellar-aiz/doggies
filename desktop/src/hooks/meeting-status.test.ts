import { expect, it } from "vitest"
import { meetingStatus } from "./meeting-status"

const post = { phase: "post", stopRequested: true, errorMsg: null, minutes: null } as const
const minutes = { path: "/project/minutes.md", text: "議事録" }
const progress = { done: 2, total: 3, audio_position_s: 2, audio_total_s: 3, seconds_per_audio_second: null, eta_s: null }

it("聞き取り、停止要求、録音確定、議事録生成を区別し、保存確認までは成功にしない", () => {
  expect(meetingStatus({ ...post, phase: "live", stopRequested: false }).step).toBe("listening")
  expect(meetingStatus({ ...post, phase: "live" }).step).toBe("stopping")
  expect(meetingStatus(post).step).toBe("recording")
  expect(meetingStatus({ ...post, postStep: "done" }).outcome).toBeUndefined()
})

it("進捗不明とゼロを区別し、文字起こし中だけ割合を返す", () => {
  const transcribing = { ...post, postStep: "transcription" } as const
  expect(meetingStatus(transcribing).transcriptionPercent).toBeNull()
  expect(meetingStatus({ ...transcribing, postProgress: { ...progress, done: 0 } }).transcriptionPercent).toBe(0)
  expect(meetingStatus({ ...transcribing, postProgress: progress }).transcriptionPercent).toBe(66)
  expect(meetingStatus({ ...post, postStep: "minutes", postProgress: progress }).transcriptionPercent).toBeUndefined()
})

it("エラーと議事録が共存するときも保存済みと一部未認識を区別する", () => {
  const error = { ...post, errorMsg: "エラー" }
  expect(meetingStatus({ ...error, postStep: "minutes" })).toMatchObject({ step: "minutes", outcome: "failed" })
  expect(meetingStatus({ ...error, minutes }).outcome).toBe("saved")
  expect(meetingStatus({ ...error, minutes, postProgress: { ...progress, failed: 1 } }))
    .toMatchObject({ outcome: "partial", failedIntervals: 1 })
})
