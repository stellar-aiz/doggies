import { errorUiMessage, uiMessage, type UiText } from "@/lib/ui-message"
import { useCallback, useMemo, useRef, useState, type ReactNode } from "react"
import { runIngest, runRegenerateMinutes } from "@/lib/shepherd"
import type { DoggiesEnvelope } from "@/lib/doggies"
import { minutesFileName } from "@/lib/utils"
import {
  MinutesJobContext,
  type GeneratedMinutes,
  type MinutesJob,
  type MinutesJobContextType,
  type StartMinutesJobOptions,
} from "@/hooks/useMinutesJob"
import type { PostMeetingStepWarning } from "@/hooks/useListenSession"

// 議事録化ジョブ（外部記録の取り込み #1294 / 未議事録の再議事録化 #1105）を projectDir 単位で
// 走らせ、状態をアプリ全体へ配る provider（#1655）。ジョブの寿命をシェパードペインのローカル
// state から切り離すことで、議事録化の最中に別プロジェクトへ切り替えてもプロセスが生き続け、
// 左ペインの Agent 一覧に稼働として残り、戻れば進捗・結果が復元される
// （ListenSessionProvider #1212 と同型）。
//
// 停止は明示操作（進捗ビューの停止ボタン → cancel）だけ。画面遷移・アンマウントでは畳まない
// （それが #1655 のバグそのもの。architecture-contract.test.ts の第 5 契約が再発を検査する）。
export function MinutesJobProvider({ children }: { children: ReactNode }) {
  const [jobs, setJobs] = useState<Record<string, MinutesJob>>({})
  const [results, setResults] = useState<MinutesJobContextType["results"]>({})
  // 実行ハンドル（projectDir → { seq, cancel, warnings }）。表示に関与しないので再 render を
  // 起こさない ref で持つ。seq は「同じプロジェクトで既に次のジョブが始まっているか」の判別に使い、
  // 停止・再試行の後に届く旧プロセスの遅延イベントで新ジョブを壊さない。warnings は
  // post_meeting_step_failed（#2204）の累積先。setJobs は非同期に適用されるため、settle が
  // 「終了直前までの warnings」を読み出せるようここに持つ（jobs[projectDir].warnings の鏡）。
  const runsRef = useRef<
    Record<string, { seq: number; cancel: () => void; warnings: PostMeetingStepWarning[]; sessionTs?: string | null }>
  >({})
  const seqRef = useRef(0)

  /** ジョブを終端させる。成功なら results へ移して jobs から外し、失敗なら failed で残す。 */
  const settle = useCallback(
    (projectDir: string, seq: number, outcome: { minutes: GeneratedMinutes } | { error: UiText }) => {
      const run = runsRef.current[projectDir]
      if (run?.seq !== seq) return // 停止済み / 次のジョブに置き換わった
      delete runsRef.current[projectDir]
      const { warnings, sessionTs } = run
      setJobs((prev) => {
        const cur = prev[projectDir]
        if (!cur) return prev
        const next = { ...prev }
        if ("error" in outcome) next[projectDir] = { ...cur, status: "failed", error: outcome.error, warnings }
        else delete next[projectDir]
        return next
      })
      if ("minutes" in outcome) {
        setResults((prev) => ({
          ...prev,
          [projectDir]: { minutes: outcome.minutes, version: (prev[projectDir]?.version ?? 0) + 1, warnings, sessionTs },
        }))
      }
    },
    []
  )

  const start = useCallback(
    ({ repoRoot, projectDir, target }: StartMinutesJobOptions) => {
      // 二重起動ガード: 同一プロジェクトで実行中なら無視（UI も進捗表示に畳むが二重防御）。
      if (runsRef.current[projectDir]) return
      const seq = ++seqRef.current
      // cancel は run 生成後に確定するため、いったんプレースホルダで登録する（onEvent が
      // 同期的に飛んできても seq 判定・warnings 蓄積が効くようにするため）。
      runsRef.current[projectDir] = { seq, cancel: () => {}, warnings: [] }
      setJobs((prev) => ({
        ...prev,
        [projectDir]: { target, startedAt: Date.now(), status: "running", warnings: [] },
      }))

      const handlers = {
        repoRoot,
        projectDir,
        onEvent: (envelope: DoggiesEnvelope) => {
          if (envelope.event === "post_meeting_started") {
            // 議事録のあとに追加の成果物を作るときの鍵（#2544）。取り込みはここで初めて分かる。
            const run = runsRef.current[projectDir]
            if (run?.seq !== seq) return
            run.sessionTs = envelope.payload.session_ts ?? null
            const sessionTs = run.sessionTs
            setJobs((prev) => {
              const cur = prev[projectDir]
              if (!cur || cur.status !== "running") return prev
              return { ...prev, [projectDir]: { ...cur, sessionTs } }
            })
          } else if (envelope.event === "minutes_written") {
            const path = envelope.payload.minutes_path
            const name = path ? minutesFileName(path) : "議事録"
            settle(projectDir, seq, {
              minutes: { name, relPath: `1_Communication/Minutes/${name}` },
            })
          } else if (envelope.event === "post_meeting_failed") {
            settle(projectDir, seq, { error: envelope.payload.error })
          } else if (envelope.event === "post_meeting_step_failed") {
            const run = runsRef.current[projectDir]
            if (run?.seq !== seq) return // 停止済み / 次のジョブに置き換わった
            run.warnings = [...run.warnings, { step: envelope.payload.step, error: envelope.payload.error }]
            const warnings = run.warnings
            setJobs((prev) => {
              const cur = prev[projectDir]
              if (!cur || cur.status !== "running") return prev
              return { ...prev, [projectDir]: { ...cur, warnings } }
            })
          }
        },
        // minutes_written も post_meeting_failed も来ないまま終了したら失敗扱いにする
        // （終端済みなら settle 側の seq 判定で無視される）。
        onClose: () => settle(projectDir, seq, { error: uiMessage("議事録化が完了しませんでした") }),
        onError: (e: unknown) => settle(projectDir, seq, { error: errorUiMessage(e) }),
      }
      const run =
        target.kind === "import"
          ? runIngest({ ...handlers, filePath: target.filePath })
          : runRegenerateMinutes({ ...handlers, sessionTs: target.sessionTs })
      // start 直後の同期イベントで既に settle 済み（= runsRef から削除済み）なら書き戻さない。
      if (runsRef.current[projectDir]?.seq === seq) runsRef.current[projectDir]!.cancel = run.cancel
    },
    [settle]
  )

  const cancel = useCallback((projectDir: string) => {
    runsRef.current[projectDir]?.cancel()
    delete runsRef.current[projectDir]
    setJobs((prev) => {
      if (!(projectDir in prev)) return prev
      const next = { ...prev }
      delete next[projectDir]
      return next
    })
  }, [])

  const dismiss = useCallback((projectDir: string) => {
    setJobs((prev) => {
      const cur = prev[projectDir]
      if (!cur || cur.status === "running") return prev
      const next = { ...prev }
      delete next[projectDir]
      return next
    })
  }, [])

  const value = useMemo<MinutesJobContextType>(
    () => ({ jobs, results, start, cancel, dismiss }),
    [jobs, results, start, cancel, dismiss]
  )

  return <MinutesJobContext.Provider value={value}>{children}</MinutesJobContext.Provider>
}
