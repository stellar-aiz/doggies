import { isListening } from "./meeting-status"
import { UiError, errorUiMessage, uiMessage } from "@/lib/ui-message"
import { useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { listActiveRecordings, requestRecordingStop, runShepherdListen, type ActiveRecording, type ListenRun } from "@/lib/shepherd"
import { recordAppDiagnostic } from "@/lib/app-log"
import { runAudioCheck, type AudioCheckMode, type AudioSelection, type AudioSource } from "@/lib/shepherd-audio"
import { REPO_ROOT } from "@/lib/repoRoot"
import { readRecordingMinutes } from "@/lib/recording-result"
import { ProjectsContext } from "@/hooks/useProjects"
import type { DoggiesEnvelope, PostMeetingTranscriptionProgress } from "@/lib/doggies"
import {
  ListenSessionContext,
  type ListenSession,
  type ListenSessionContextType,
  type StartListenOptions,
} from "@/hooks/useListenSession"

function waitingForInput(cur: ListenSession, source: string) {
  return {
    audioInputs: { ...cur.audioInputs, [source]: 'waiting' as const },
    audioPeaks: { ...cur.audioPeaks, [source]: null },
    audioInputAt: { ...cur.audioInputAt, [source]: Date.now() },
  }
}

// 会議セッション（shepherd listen/join）を会議 1 本ごとに走らせ、状態をアプリ全体へ配る
// provider（#1212）。セッションの寿命をシェパードペインのローカル state から切り離すことで、
// listen 中に別プロジェクトへ切り替えても会議が生き続け、サイドバーが聞き取り中プロジェクトを
// 示せる。
//
// 不変則: live（聞き取り中）は高々 1 本（マイク・システム音声はマシンに 1 系統しか無いため。
// #1212 の設計判断）。stop 後の post（議事録生成）はバックグラウンドで走り続けるため、
// 「A を停止して B で開始」の間は A=post / B=live が Record 上で並存する。同じプロジェクトでも
// 並存しうるので（#3474）、状態・ハンドル・イベントの宛先はすべて会議 id をキーにする。
export function ListenSessionProvider({ children }: { children: ReactNode }) {
  const [sessions, setSessions] = useState<Record<string, ListenSession>>({})
  // 実行ハンドル（会議 id → run）。表示に関与しないので再 render を起こさない ref で持つ。
  const runsRef = useRef<Record<string, ListenRun>>({})
  // 聞き取り中（live かつ未停止要求）の会議 id。start の二重起動 guard を同期的に判定する
  // ための鏡。stop/kill/post 遷移/close で外す。
  const liveIdRef = useRef<string | null>(null)
  const seqRef = useRef(0)
  const meetingSeqRef = useRef(0)
  // 見つけ直した録音の終了確認のタイマー（Issue #306。会議 id → timer）。二重に確かめないためと、外すときに止めるため。
  const endWatchRef = useRef<Record<string, number>>({})
  // 登録済み案件。ProjectsProvider の外（単体テスト等）では見つけ直しを行わない。
  const projectsContext = useContext(ProjectsContext)

  const patch = useCallback(
    (id: string, next: Partial<ListenSession> | ((cur: ListenSession) => Partial<ListenSession>)) => {
      setSessions((prev) => {
        const cur = prev[id]
        if (!cur) return prev // 既に clear 済みなら無視（kill 後の遅延イベント等）
        return { ...prev, [id]: { ...cur, ...(typeof next === "function" ? next(cur) : next) } }
      })
    },
    []
  )

  const handleEvent = useCallback(
    (id: string, envelope: DoggiesEnvelope) => {
      switch (envelope.event) {
        case "chat_available":
          patch(id, { chatAvailable: envelope.payload.available, chatError: envelope.payload.reason || null })
          break
        case "chat_message":
        case "chat_reply":
          patch(id, (cur) => ({
            chatMessages: [...(cur.chatMessages ?? []), { id: seqRef.current++, role: envelope.event === "chat_message" ? "user" as const : "assistant" as const, text: envelope.payload.text }],
            chatPending: envelope.event !== "chat_reply",
            ...(envelope.event === "chat_reply" ? { liveStatus: "listening" as const } : {}),
          }))
          break
        case "listen_started":
          patch(id, { startedAt: Date.now(), sessionTs: envelope.payload.session_ts ?? null })
          break
        case "audio_device_selected": {
          // 選択と収音は別。新しいフレームが届くまで、前の機器の値を表示しない。
          const { source, device_id } = envelope.payload
          patch(id, cur => {
            const audioFailures = { ...cur.audioFailures }
            const audioTargets = { ...cur.audioTargets }
            delete audioFailures[source]
            delete audioTargets[source]
            return {
              audioFailures, audioTargets,
              audioSelection: { ...cur.audioSelection, [source]: device_id },
              ...waitingForInput(cur, source),
            }
          })
          break
        }
        case "audio_capture_started":
          patch(id, (cur) => ({
            liveStatus: cur.liveStatus === "starting" ? "listening" : cur.liveStatus,
            statusLine: uiMessage("音声キャプチャを開始しました"),
            audioInputs: { ...cur.audioInputs, [cur.joinUrl ? 'meeting' : envelope.payload.source]: 'waiting' },
          }))
          break
        case "audio_input_status":
          // 入力が届けば、その音源の「届いていない」（missing、#45）もこの上書きで終わる。
          patch(id, (cur) => ({
            liveStatus: cur.liveStatus === 'starting' ? 'listening' : cur.liveStatus,
            audioInputs: { ...cur.audioInputs, [envelope.payload.source]: envelope.payload.state },
            joinProgress: undefined,
            audioPeaks: { ...cur.audioPeaks, [envelope.payload.source]: envelope.payload.peak ?? null },
            audioInputAt: { ...cur.audioInputAt, [envelope.payload.source]: Date.now() },
            // どれかの音源に音が戻ったら、両方の無音の案内（#345）を下げる。
            audioInputsSilent: envelope.payload.state === 'active' ? false : cur.audioInputsSilent,
          }))
          break
        case "audio_capture_target": {
          const { source, mode, name } = envelope.payload
          patch(id, (cur) => ({
            audioTargets: { ...cur.audioTargets, [source]: { mode, name } },
            // 自動追従で取得先が変わる場合にも、前の機器のピークを持ち越さない。
            ...(cur.audioTargets?.[source] && cur.audioInputs?.[source] !== 'failed' ? waitingForInput(cur, source) : {}),
          }))
          break
        }
        case "remote_audio_missing": {
          // 取得失敗と同じく、その音源の入力状態にする（次の audio_input_status が上書きするまで）。
          // 取得失敗は終端状態なので、その後に届いても書き換えない（収音が止まった後も Core の見張りは続く）。
          // 案内に使う対象は audioTargets にある（直前の audio_capture_target）。payload の対象は RunLog と同じ記録用。
          const { source, mode, name } = envelope.payload
          patch(id, (cur) => ({
            audioInputs: cur.audioInputs?.[source] === 'failed' ? cur.audioInputs : { ...cur.audioInputs, [source]: 'missing' as const },
            audioTargets: cur.audioTargets?.[source] ? cur.audioTargets : { ...cur.audioTargets, [source]: { mode, name } },
          }))
          break
        }
        case "audio_inputs_silent":
          // statusLine は後続の info に上書きされるので使わない。専用の欄に、音が戻るまで残す（#345）。
          patch(id, { audioInputsSilent: true })
          break
        case "audio_capture_failed":
          // statusLine は後続の info に上書きされるので使わない。専用の欄に再指定または会議終了まで残す（#2570）。
          patch(id, (cur) => ({
            audioInputs: { ...cur.audioInputs, [envelope.payload.source]: 'failed' as const },
            audioFailures: { ...cur.audioFailures, [envelope.payload.source]: envelope.payload.reason },
          }))
          break
        case "spine_failed":
          if (envelope.payload.spine === 'capture' || envelope.payload.spine === 'transcription')
            patch(id, { liveRecognition: 'failed', liveRecognitionFailedSource: envelope.payload.spine })
          break
        case "join_progress":
          // 入室は収音の開始を保証しない。最初の音声が届くまで、他の通知で案内を消さない。
          patch(id, (cur) => ({
            joinProgress: cur.audioInputAt?.meeting === undefined ? envelope.payload.message : undefined,
            ...(envelope.payload.phase === "joined" && cur.audioInputAt?.meeting === undefined
              ? { audioInputs: { ...cur.audioInputs, meeting: "waiting" as const } } : {}),
          }))
          break
        case "bot_joined":
          patch(id, { statusLine: uiMessage("会議に参加しました（{{value0}}）", { value0: envelope.payload.provider }) })
          break
        case "transcript_appended": {
          const { source, text } = envelope.payload
          patch(id, (cur) => ({
            liveStatus: cur.liveStatus === "starting" ? "listening" : cur.liveStatus,
            // ティッカー用途なので直近 200 行だけ保持する（全文は transcript.txt が正）。
            transcript: [...cur.transcript.slice(-199), { id: seqRef.current++, source, text }],
            liveRecognition: 'receiving',
          }))
          break
        }
        case "status_changed":
          patch(id, { liveStatus: envelope.payload.state })
          break
        case "pre_meeting_loaded":
          if (envelope.payload.loaded && envelope.payload.root_question)
            patch(id, { rootQuestion: envelope.payload.root_question })
          break
        case "info":
        case "warning":
          patch(id, { statusLine: envelope.payload.message })
          break
        case "error":
          patch(id, { errorMsg: envelope.payload.message })
          break
        case "post_meeting_started":
          if (liveIdRef.current === id) liveIdRef.current = null
          patch(id, (cur) => ({ phase: "post", postStep: 'recording', chatAvailable: false, chatPending: false, sessionTs: envelope.payload.session_ts ?? cur.sessionTs ?? null }))
          break
        case "post_meeting_progress": {
          const { step, ...detail } = envelope.payload
          patch(id, typeof detail.done === 'number' && typeof detail.total === 'number'
            ? { postStep: step, postProgress: detail as PostMeetingTranscriptionProgress }
            : { postStep: step })
          break
        }
        case "post_meeting_step_started":
          if (envelope.payload.step === 'minutes') patch(id, { postStep: 'minutes' })
          break
        case "minutes_written":
          patch(id, { postStep: 'done', minutes: { path: envelope.payload.minutes_path, text: envelope.payload.text } })
          break
        case "post_meeting_failed":
          patch(id, { errorMsg: envelope.payload.error })
          break
        case "post_meeting_step_failed":
          patch(id, (cur) => ({
            warnings: [...cur.warnings, { step: envelope.payload.step, error: envelope.payload.error }],
          }))
          break
        default:
          break
      }
    },
    [patch]
  )

  const handleClose = useCallback((id: string, result: { code: number | null; signal: number | null }) => {
    delete runsRef.current[id]
    if (liveIdRef.current === id) liveIdRef.current = null
    setSessions((prev) => {
      const cur = prev[id]
      if (!cur) return prev
      // post（議事録表示）到達済みなら従来どおり画面を維持する。ただし議事録もエラーも
      // 受け取れないままプロセスが死んだ場合は「議事録生成中」が永久に消えないので失敗終端へ移す
      // （#1728）。停止エスカレーションの kill が真因だが、クラッシュ等の別経路でも同じ固着に
      // なるため、生成中の表示はプロセスの生存を条件にする。
      if (cur.phase === "post") {
        if (cur.minutes == null && cur.errorMsg == null) {
          return {
            ...prev,
            [id]: {
              ...cur,
              phase: "failed",
              processExited: true,
              errorMsg: uiMessage("議事録の生成が完了する前にシェパードが終了しました。1_Communication/Minutes を確認してください。"),
            },
          }
        }
        return { ...prev, [id]: { ...cur, processExited: true } }
      }
      if (!cur.errorMsg && (result.signal != null || result.code !== 0)) {
        return { ...prev, [id]: { ...cur, phase: "failed", processExited: true, errorMsg: uiMessage("聴取が途中で終了しました。保存された録音とアプリログを確認してください。") } }
      }
      // live のままエラーで終了したセッションは、議事録生成中と混同しない failed 終端状態へ移す。
      // ElapsedClock と「終了」を消し、「スタンバイに戻る」で明示的に畳ませる（#1699）。
      if (cur.errorMsg) return { ...prev, [id]: { ...cur, phase: "failed", processExited: true } }
      // live のままエラー無しで終了した（transcript 空で post スキップ）ならセッションごと畳む。
      const next = { ...prev }
      delete next[id]
      return next
    })
  }, [])

  // ペインが切り替わっても、確認音が会議に混ざらないように起動を排他する。
  const [checkingAudio, setCheckingAudio] = useState<AudioCheckMode | null>(null)
  const checkingRef = useRef(false)
  const checkAudio = useCallback(async (mode: AudioCheckMode, selection?: AudioSelection) => {
    if (checkingRef.current || (mode !== "devices" && (liveIdRef.current || Object.values(sessions).some(s => s.phase === "live")))) {
      throw new UiError("音源を使用中です")
    }
    checkingRef.current = true
    setCheckingAudio(mode)
    try {
      return await runAudioCheck(REPO_ROOT, mode, selection)
    } finally {
      checkingRef.current = false
      setCheckingAudio(null)
    }
  }, [sessions])

  const start = useCallback(
    (options: StartListenOptions) => {
      const { repoRoot, projectDir, projectName, joinUrl, language } = options
      // 聞き取り中は 1 本のみ。UI 側もシングルトン案内で guard するが二重防御。
      if (liveIdRef.current || checkingRef.current) return
      const id = `listen-${++meetingSeqRef.current}`
      liveIdRef.current = id
      setSessions((prev) => ({
        ...prev,
        [id]: newSession(id, projectDir, projectName, {
          liveStatus: "starting",
          joinUrl: joinUrl ?? null,
          audioSelection: options.audioSelection,
          audioInputs: (joinUrl ? { meeting: 'waiting' } : { onsite: 'waiting', remote: 'waiting' }) as Record<string, 'waiting'>,
          statusLine: uiMessage("起動中…"),
          startedAt: Date.now(),
        }),
      }))
      runsRef.current[id] = runShepherdListen({
        repoRoot,
        projectDir,
        joinUrl,
        audioSelection: options.audioSelection,
        language,
        onBackendResolved: (backend) => patch(id, { backend }),
        onEvent: (envelope) => handleEvent(id, envelope),
        onClose: (result) => handleClose(id, result),
        onError: (e: unknown) => patch(id, { errorMsg: errorUiMessage(e) }),
      })
    },
    [handleEvent, handleClose, patch]
  )

  // 再接続後は wire がないので、録音から会議後処理まで同じ会議を追う。
  // 停止を送れたことは録音の終了ではない。議事録はこの後も同じプロセスが作り、既存の一覧に出る。
  const watchUntilEnded = useCallback((id: string, target: RecordingTarget) => {
    if (endWatchRef.current[id] != null) return
    const check = () => {
      endWatchRef.current[id] = window.setTimeout(() => {
        listActiveRecordings({ repoRoot: REPO_ROOT, projectDirs: [target.projectDir] })
          .then(async ({ recordings, uncheckedProjectDirs }) => {
            // 確かめられなかった（一時的に読めない等）ときは、録音が終わったとは言えない。表示を残して確かめ直す。
            if (uncheckedProjectDirs.includes(target.projectDir)) return check()
            const current = recordings.find((r) => r.sessionTs === target.sessionTs)
            if (current) {
              if (current.post) patch(id, recoveredProgress(current.post))
              return check()
            }
            const minutes = await readRecordingMinutes(target.projectDir, target.sessionTs)
            delete endWatchRef.current[id]
            if (liveIdRef.current === id) liveIdRef.current = null
            recordAppDiagnostic({ event: "listen_session", operation: "shepherd_rediscover_ended", session: target.sessionTs })
            patch(id, minutes
              ? { phase: "post", postStep: "done", minutes, processExited: true }
              : { phase: "post", processExited: true, errorMsg: uiMessage("議事録の生成が完了する前にシェパードが終了しました。1_Communication/Minutes を確認してください。") })
          })
          // 問い合わせの失敗（理由は CLI の stderr → applog）は録音の終了ではない。表示を残して確かめ直す。
          .catch(() => check())
      }, REDISCOVERED_END_POLL_MS)
    }
    check()
  }, [patch])

  // 見つけ直した録音は子のハンドルを持たないので、会議に載っている案件とセッション ID へ `shepherd stop` を送る（Issue #306）。
  const stopRediscovered = useCallback(
    (id: string, target: RecordingTarget, reason: "end_button" | "stop_and_start") => {
      if (liveIdRef.current === id) liveIdRef.current = null
      recordAppDiagnostic({ event: "listen_stop", operation: "shepherd_rediscover", session: target.sessionTs, reason })
      patch(id, { stopRequested: true, backgrounded: true, statusLine: uiMessage("終了処理中…（議事録を生成します）") })
      requestRecordingStop({ repoRoot: REPO_ROOT, ...target })
        .then(() => watchUntilEnded(id, target))
        .catch((e: unknown) => {
          // 送れなければ録音は続いている。表示を残し、理由を出して「終了」を押し直せるようにする。
          if (liveIdRef.current == null) liveIdRef.current = id
          patch(id, {
            stopRequested: false, backgrounded: false,
            statusLine: uiMessage("停止を要求できませんでした: {{value0}}", { value0: e instanceof Error ? e.message : String(e) }),
          })
        })
    },
    [patch, watchUntilEnded]
  )

  // 起動時（画面の読み込み直しを含む）に一度だけ、登録済みの全案件で録音中の会議を問い合わせ、
  // 画面が持っていない録音を会議として載せる（Issue #306）。id を session_ts から作るので、同じ録音を二重に載せない。
  const rediscoveryStartedRef = useRef(false)
  const projectsLoaded = projectsContext?.initialLoaded ?? false
  useEffect(() => {
    if (!projectsLoaded || rediscoveryStartedRef.current || !projectsContext) return
    rediscoveryStartedRef.current = true
    const projects = projectsContext.projects
    if (projects.length === 0) return
    listActiveRecordings({ repoRoot: REPO_ROOT, projectDirs: projects.map((p) => p.path) })
      .then(({ recordings: found }) => {
        // 見つからなかったことも残す（問い合わせ自体は child_spawn / child_close の operation=shepherd_active）。
        if (found.length === 0) recordAppDiagnostic({ event: "listen_session", operation: "shepherd_rediscover_none" })
        for (const rec of found) adopt(rec, projects.find((p) => p.path === rec.projectDir)?.name ?? rec.projectDir)
      })
      .catch(() => recordAppDiagnostic({ event: "listen_session", operation: "shepherd_rediscover_failed" }))
    function adopt(rec: ActiveRecording, projectName: string) {
      // 別の案件が同じ秒に録音を始めても取り違えないよう、案件も id に含める。
      const id = `rediscovered-${rec.projectDir}-${rec.sessionTs}`
      recordAppDiagnostic({ event: "listen_session", operation: "shepherd_rediscover", session: rec.sessionTs })
      if (!rec.stopRequested && liveIdRef.current == null) liveIdRef.current = id
      setSessions((prev) => {
        if (id in prev || Object.values(prev).some((s) => s.projectDir === rec.projectDir && s.sessionTs === rec.sessionTs)) return prev
        return { ...prev, [id]: rediscoveredSession(id, rec, projectName) }
      })
      if (rec.stopRequested) watchUntilEnded(id, { projectDir: rec.projectDir, sessionTs: rec.sessionTs })
    }
  }, [projectsLoaded, projectsContext, watchUntilEnded])

  useEffect(() => () => {
    for (const timer of Object.values(endWatchRef.current)) window.clearTimeout(timer)
  }, [])

  const stop = useCallback(
    (id: string, reason: "end_button" | "stop_and_start" = "end_button") => {
      const cur = sessions[id]
      if (cur?.rediscovered && cur.sessionTs) return stopRediscovered(id, { projectDir: cur.projectDir, sessionTs: cur.sessionTs }, reason)
      // host 停止センチネルを送ると、listen は次の polling（最大 0.5 秒）で音声を畳む。
      // UI 上は停止要求と同時に聞き取り中扱いを外し、同じ案件でも次の聞き取りを許可する。
      if (liveIdRef.current === id) liveIdRef.current = null
      patch(id, { chatAvailable: false, chatPending: false, stopRequested: true, backgrounded: true, statusLine: uiMessage("終了処理中…（議事録を生成します）") })
      runsRef.current[id]?.stop(reason)
    },
    [sessions, patch, stopRediscovered]
  )

  const kill = useCallback((id: string, reason: "force_button" = "force_button") => {
    if (liveIdRef.current === id) liveIdRef.current = null
    patch(id, { chatAvailable: false, chatPending: false })
    runsRef.current[id]?.kill(reason)
  }, [patch])

  // 終了処理中の「戻る」（#3474）。プロセスもハンドルも残すので、後処理の進み具合・完了・失敗は
  // この会議の状態に届き続け、作業一覧から開き直せば強制終了もできる（#1728 の出口を失わない）。
  const background = useCallback((id: string) => patch(id, { backgrounded: true }), [patch])

  const clear = useCallback((id: string) => {
    setSessions((prev) => {
      if (!prev[id]?.processExited || !prev[id].backgrounded) return prev
      const next = { ...prev }
      delete next[id]
      return next
    })
  }, [])

  const chatSendingRef = useRef(new Set<string>())
  const sendChat = useCallback(async (id: string, question: string) => {
    const cur = sessions[id]
    const run = runsRef.current[id]
    if (!cur?.chatAvailable || cur.phase !== 'live' || cur.stopRequested || cur.processExited || cur.chatPending || !run?.chat || chatSendingRef.current.has(id)) {
      throw new UiError('会議チャットは利用できません')
    }
    chatSendingRef.current.add(id)
    patch(id, { chatPending: true, chatError: null })
    try { await run.chat(question) }
    catch (error) {
      patch(id, { chatPending: false, chatError: error instanceof Error ? error.message : String(error) })
      throw error
    } finally { chatSendingRef.current.delete(id) }
  }, [sessions, patch])

  const selectAudio = useCallback(async (id: string, source: AudioSource, deviceId: string | null) => {
    const select = runsRef.current[id]?.selectAudio
    if (!select || liveIdRef.current !== id) throw new UiError("音源を変更できませんでした")
    await select(source, deviceId)
  }, [])

  const liveSession = useMemo(
    () => Object.values(sessions).find(isListening) ?? null,
    [sessions]
  )

  // 議事録生成中（post かつ未完了）のセッション（#1274）。live を停止して別プロジェクトで
  // 開始すると停止側は post をバックグラウンド継続するため、live（高々 1 本）とは別に複数
  // 並存しうる。サイドバーが live の聞き取り中ドットと区別して「議事録生成中」を示すために購読する。
  const generatingSessions = useMemo(
    () => Object.values(sessions).filter((s) => s.phase === "post" && s.minutes == null && s.errorMsg == null),
    [sessions]
  )

  const value = useMemo<ListenSessionContextType>(
    () => ({ sessions, liveSession, generatingSessions, start, stop, kill, background, clear, sendChat, checkingAudio, checkAudio, selectAudio }),
    [sessions, liveSession, generatingSessions, start, stop, kill, background, clear, sendChat, checkingAudio, checkAudio, selectAudio]
  )

  return <ListenSessionContext.Provider value={value}>{children}</ListenSessionContext.Provider>
}

/** 見つけ直した録音の終了を確かめる間隔（Issue #306）。停止の目印は 0.5 秒おきに見られ、録音を畳むのに数秒〜十数秒かかる。 */
const REDISCOVERED_END_POLL_MS = 3_000

/** `session_ts`（`YYYYMMDD-HHMMSS`、端末の現地時刻）から録音の開始時刻を求める。形が違えば null（経過時間を出さない）。 */
function sessionStartedAt(sessionTs: string): number | null {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})$/.exec(sessionTs)
  if (!m) return null
  const [y, mo, d, h, mi, se] = m.slice(1).map(Number)
  return new Date(y, mo - 1, d, h, mi, se).getTime()
}

/** 停止と終了確認の宛先（Issue #306）。見つけ直した録音の会議が持つ案件とセッション ID。 */
type RecordingTarget = { projectDir: string; sessionTs: string }

/** 聞き取りを始めたばかりの会議。開始の仕方で違う項目だけを `diff` で渡す。配列・オブジェクトは会議ごとに作る。 */
function newSession(
  id: string,
  projectDir: string,
  projectName: string,
  diff: Pick<ListenSession, "liveStatus" | "audioInputs" | "statusLine" | "startedAt"> & Partial<ListenSession>,
): ListenSession {
  return {
    id,
    projectDir,
    projectName,
    phase: "live",
    audioInputAt: {},
    liveRecognition: "waiting",
    liveRecognitionFailedSource: null,
    postStep: "recording",
    errorMsg: null,
    transcript: [],
    chatMessages: [],
    chatAvailable: false,
    chatPending: false,
    chatError: null,
    rootQuestion: null,
    stopRequested: false,
    minutes: null,
    processExited: false,
    warnings: [],
    ...diff,
  }
}

function recoveredProgress({ step, ...detail }: NonNullable<ActiveRecording["post"]>): Partial<ListenSession> {
  return {
    phase: "post", postStep: step,
    postProgress: typeof detail.total === "number" && typeof detail.done === "number"
      ? detail as PostMeetingTranscriptionProgress : null,
  }
}

function rediscoveredSession(id: string, rec: ActiveRecording, projectName: string): ListenSession {
  return newSession(id, rec.projectDir, projectName, {
    rediscovered: true,
    ...(rec.post && recoveredProgress(rec.post)),
    liveStatus: "listening",
    audioInputs: {},
    statusLine: rec.stopRequested
      ? uiMessage("終了処理中…（議事録を生成します）")
      : uiMessage("画面を開き直す前から続いている録音です。終了すると議事録を作成します。"),
    startedAt: sessionStartedAt(rec.sessionTs),
    stopRequested: rec.stopRequested,
    backgrounded: rec.stopRequested || !!rec.post,
    sessionTs: rec.sessionTs,
  })
}
