import type { UiText } from "@/lib/ui-message"
import { createContext, useContext } from "react"

import type { ShepherdBackend, ShepherdLanguage } from "@/lib/shepherd"
import type { AudioCheck, AudioCheckMode, AudioSelection, AudioSource } from "@/lib/shepherd-audio"
import type { AudioCaptureTarget, PostMeetingTranscriptionProgress } from "@/lib/doggies"

// 会議セッション（shepherd listen/join）の共有 state 型（#1212）。人間向けの描画は
// シェパードペイン側が行い、ここでは wire イベントから積んだ raw な状態だけを運ぶ
// （hooks 層はデータ配布に徹する）。

export type ListenPhase = "live" | "post" | "failed"

export type TranscriptLine = { id: number; source: "onsite" | "remote"; text: string }

/**
 * post-meeting の成果物ステップ（`pdf` #2042 / `slack` #2072）が soft-fail した記録
 * （`post_meeting_step_failed` wire、#2204）。議事録自体は書けているので run は失敗扱いに
 * しない — `minutes_written` による完了遷移とは独立に積み、完了表示の横に warn として見せる。
 */
export type PostMeetingStepWarning = { step: string; error: string }

// 実行中の会議 1 本。共有 state へ昇格させることで（#1212）、listen 中に別プロジェクトへ
// 切り替えても会議が生き続け、戻れば live 画面に復帰でき、サイドバーが聞き取り中プロジェクトを
// 示せる。セッションはシェパードペインのアンマウントやプロジェクト切替に紐づかない（provider は
// App 直下に常駐する）。同じプロジェクトでも、前の会議の後処理中に次の会議を始められるので
// （#3474）、キーはプロジェクトではなく会議 1 本ごとの id。
export type ListenSession = {
  /** 会議 1 本の識別子。開始時に desktop が振る（session_ts は起動後にしか届かないため）。 */
  id: string
  /** セッションが聴いているプロジェクトの絶対パス（開始時に固定）。 */
  projectDir: string
  /** 画面の読み込み直し等で録音の子のハンドルを失った後、`shepherd active` で見つけ直した録音（Issue #306）。
   *  止める（`shepherd stop`）ことだけができ、音声入力・文字起こし・チャット・強制終了は持たない。 */
  rediscovered?: boolean
  /** 利用者が終了処理中に「戻る」を押し、画面の主役から外した会議（#3474）。処理は続く。 */
  backgrounded?: boolean
  /** 起動時に確定した backend。会議直後の追加成果物へ渡す。 */
  backend?: ShepherdBackend
  /** サイドバー・シングルトン案内の表示用プロジェクト名。 */
  projectName: string
  joinUrl?: string | null
  phase: ListenPhase
  liveStatus: "starting" | "listening" | "thinking"
  audioSelection?: AudioSelection
  audioInputs?: Record<string, 'waiting' | 'active' | 'silent' | 'missing' | 'failed'>
  audioInputAt?: Record<string, number>
  /** 取得が止まった音源と理由（#2570）。再指定または会議終了まで残す。 */
  audioFailures?: Record<string, string>
  /** 音源ごとの実収音ピークと取得先。 */
  audioPeaks?: Record<string, number | null>
  audioTargets?: Record<string, AudioCaptureTarget>
  /** マイクにも PC 音声にも続けて音が無い（#345）。どれかの音源に音が戻るまで出す。 */
  audioInputsSilent?: boolean
  liveRecognition?: 'waiting' | 'receiving' | 'failed'
  liveRecognitionFailedSource?: string | null
  postStep?: 'recording' | 'transcription' | 'minutes' | 'done'
  /** 文字起こしの区間ごとの進み具合（#2954）。届くまでは無い。 */
  postProgress?: PostMeetingTranscriptionProgress | null
  joinProgress?: string
  statusLine: UiText | null
  errorMsg: UiText | null
  transcript: TranscriptLine[]
  /** private chat はこの会議のメモリだけに保持する。 */
  chatMessages?: { id: number; role: 'user' | 'assistant'; text: string }[]
  chatAvailable?: boolean
  chatPending?: boolean
  chatError?: string | null
  rootQuestion: string | null
  startedAt: number | null
  stopRequested: boolean
  minutes: { path: string | null; text: string } | null
  /** 録音セッション ID（`listen_started` / `post_meeting_started` の `session_ts`）。議事録のあとに
   *  追加の成果物を作るときの鍵（#2544）と、「戻る」の記録（#3474）に使う。起動直後は無い。 */
  sessionTs?: string | null
  processExited: boolean
  /** post-meeting の成果物ステップ（slack/pdf）が soft-fail した記録（#2204）。順不同で積む。 */
  warnings: PostMeetingStepWarning[]
}

export type StartListenOptions = {
  repoRoot: string
  projectDir: string
  projectName: string
  /** オンライン会議の URL。指定時は join、省略時はローカルマイクの listen。 */
  joinUrl?: string
  audioSelection?: AudioSelection
  /** 文字起こし言語（`--lang`）。省略時は CLI 既定と同じ `ja`（#1732）。 */
  language?: ShepherdLanguage
}

export type ListenSessionContextType = {
  /** 実行中セッション（会議 id → 状態）。live は高々 1 本、post（議事録生成）は同じプロジェクトでも
   *  並存しうる（#3474）。プロジェクトで引くときは `projectDir` で絞る。 */
  sessions: Record<string, ListenSession>
  /** 聞き取り中（live かつ未停止要求）のセッション。無ければ null。サイドバーのインジケータと
   *  シングルトン案内が参照する。 */
  liveSession: ListenSession | null
  /** 議事録生成中（post かつ未完了）のセッション。live を止めて別プロジェクトで開始した際に
   *  並存しうる。サイドバーが live の聞き取り中ドットと区別して表示するために参照する（#1274）。 */
  generatingSessions: ListenSession[]
  checkingAudio?: AudioCheckMode | null
  selectAudio?: (id: string, source: AudioSource, deviceId: string | null) => Promise<void>
  checkAudio?: (mode: AudioCheckMode, selection?: AudioSelection) => Promise<AudioCheck>
  start: (options: StartListenOptions) => void
  /** graceful 停止（host センチネル → 議事録生成まで走って自然終了）。 */
  stop: (id: string, reason?: "end_button" | "stop_and_start") => void
  /** プロセスツリーごと強制終了。stop が効かないときの唯一の出口で、ユーザーが「強制終了」を
   *  押したときだけ走る（時間経過を根拠にした自動エスカレーションは持たない。#1728）。 */
  kill: (id: string, reason?: "force_button") => void
  /** 終了処理中の「戻る」（#3474）。プロセスも状態も残し、画面の主役から外すだけ。 */
  background: (id: string) => void
  /** post 完了後「スタンバイに戻る」でセッションを破棄する。 */
  clear: (id: string) => void
  sendChat?: (id: string, question: string) => Promise<void>
}

// ListenSessionProvider は listen-session-provider.tsx に分離（コンポーネントと非コンポーネントの
// 混在 export を避ける。secrets-provider / useSecrets と同じ規約）。
export const ListenSessionContext = createContext<ListenSessionContextType | null>(null)

export function useListenSession() {
  const context = useContext(ListenSessionContext)
  if (!context) {
    throw new Error("useListenSession must be used within ListenSessionProvider")
  }
  return context
}
