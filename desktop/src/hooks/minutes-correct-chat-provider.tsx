import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { runShepherdCorrect } from "@/lib/chat"
import { formatTurnErrorMessage, turnErrorUiMessage } from "@/lib/turn-error"
import { REPO_ROOT } from "@/lib/repoRoot"
import {
  MinutesCorrectChatContext,
  conversationId,
  type MinutesCorrectChat,
  type MinutesCorrectChatContextType,
  type MinutesCorrectTurn,
} from "@/hooks/useMinutesCorrectChat"

// 議事録メンテ（`shepherd correct`、#1277）の実行と会話を「会話」単位で持つ provider（#1999）。
//
// listen（#1212）/ 議事録化（#1655）/ 文脈メンテ（#1947）と同じく、実行そのものをここに置く。
// ペインとチャットは購読して描画するだけになり、停止は明示操作（停止ボタン → cancel）だけになる。
// 議事録を閉じる・別の議事録を開く・プロジェクトを切り替える・会議を始める、のいずれでも畳まない
// （architecture-contract.test.ts の「長時間実行の寿命は provider が持つ」契約）。
// 稼働は agent-runs-provider がここの chats から導出する。
//
// 会話の単位は projectDir + chatKey（開いた時点の相対パス）である。**議事録の現在パスでは
// ない**: リネーム（#1463）でパスは動くが会話は続くので、動かない値を identity にする。
// 同じ値が CLI の `--conversation-key` にも渡り、confined session tmp のキーになる（#1998）。
//
// 再起動後の Codex/Claude resume に必要な ID と現在パスだけを保存する。本文・依頼は保存しない。
const STORAGE_KEY = "doggies:shepherd-correct:sessions-v1"

function restoredChats(): Record<string, MinutesCorrectChat> {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}")
    if (!saved || typeof saved !== "object" || Array.isArray(saved)) return {}
    const chats: Record<string, MinutesCorrectChat> = {}
    for (const [id, value] of Object.entries(saved)) {
      if (!value || typeof value !== "object") continue
      const entry = value as Record<string, unknown>
      if (typeof entry.minutesRelPath !== "string" || typeof entry.sessionId !== "string") continue
      chats[id] = {
        minutesRelPath: entry.minutesRelPath,
        sessionId: entry.sessionId,
        turns: [],
        thinking: false,
        updatedVersion: 0,
      }
    }
    return chats
  } catch {
    return {}
  }
}

export function MinutesCorrectChatProvider({ children }: { children: ReactNode }) {
  const [chats, setChats] = useState<Record<string, MinutesCorrectChat>>(restoredChats)
  useEffect(() => {
    try {
      const sessions = Object.fromEntries(
        Object.entries(chats)
          .filter(([, chat]) => chat.sessionId)
          .map(([id, chat]) => [id, { minutesRelPath: chat.minutesRelPath, sessionId: chat.sessionId }])
      )
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(sessions))
    } catch {
      // Storage failure leaves the running conversation usable; restart will begin a fresh chat.
    }
  }, [chats])
  // 実行ハンドル（会話 ID → { seq, cancel }）。表示に関与しないので再 render を起こさない
  // ref で持つ。seq は「停止・再送の後に届く旧プロセスの遅延イベント」で新しい状態を壊さない印。
  const runsRef = useRef<Record<string, { seq: number; cancel: () => void }>>({})
  const seqRef = useRef(0)

  const patch = useCallback((id: string, next: (cur: MinutesCorrectChat) => MinutesCorrectChat) => {
    setChats((prev) => {
      const cur = prev[id]
      if (!cur) return prev
      return { ...prev, [id]: next(cur) }
    })
  }, [])

  const send = useCallback<MinutesCorrectChatContextType["send"]>(
    ({ projectDir, chatKey, minutesRelPath, prompt, resumeSessionId }) => {
      const id = conversationId({ projectDir, chatKey })
      if (runsRef.current[id]) return // 二重起動ガード（UI も送信ボタンを畳むが二重防御）
      const seq = ++seqRef.current
      const turnId = `mcc-${seq}`
      setChats((prev) => {
        const cur = prev[id] ?? { minutesRelPath, turns: [], thinking: false, updatedVersion: 0 }
        return {
          ...prev,
          [id]: {
            ...cur,
            turns: [...cur.turns, { id: turnId, prompt }],
            thinking: true,
            activity: undefined,
            turnStartedAt: Date.now(),
          },
        }
      })

      /** 応答（成功も失敗も）を会話へ書き戻して走行状態を畳む。停止後の遅延到着は seq で捨てる。 */
      const settle = (
        patchTurn: Partial<MinutesCorrectTurn>,
        extra?: { sessionId?: string; minutesRelPath?: string; bumpUpdated?: boolean }
      ) => {
        if (runsRef.current[id]?.seq !== seq) return
        delete runsRef.current[id]
        setChats((prev) => {
          const cur = prev[id]
          if (!cur) return prev
          return {
            ...prev,
            [id]: {
              ...cur,
              // A turn may finish after the file moved. Only a rename from this
              // turn supersedes the location already resolved by the preview.
              minutesRelPath: extra?.minutesRelPath && extra.minutesRelPath !== minutesRelPath
                ? extra.minutesRelPath : cur.minutesRelPath,
              sessionId: extra?.sessionId ?? cur.sessionId,
              turns: cur.turns.map((t) => (t.id === turnId ? { ...t, ...patchTurn } : t)),
              thinking: false,
              activity: undefined,
              turnStartedAt: undefined,
              updatedVersion: cur.updatedVersion + (extra?.bumpUpdated ? 1 : 0),
            },
          }
        })
      }

      const run = runShepherdCorrect({
        repoRoot: REPO_ROOT,
        projectDir,
        minutesPath: minutesRelPath,
        conversationKey: chatKey,
        prompt,
        resumeSessionId,
        onActivity: ({ tool, hint }) => patch(id, (cur) => ({ ...cur, activity: hint ? `${tool} ${hint}` : tool })),
        // セッションタイトル（#1963）。correct は `議事録メンテ: {ファイル名}` を CLI が決定論で流す。
        onTitle: (title) => patch(id, (cur) => ({ ...cur, title })),
      })
      runsRef.current[id] = { seq, cancel: run.cancel }
      run.promise
        .then(({ sessionId: nextSession, text, minutesChanged, minutesPath }) =>
          settle(
            { reply: text, changed: minutesChanged ?? null },
            {
              sessionId: nextSession,
              // リネーム（#1463）は Python 側が新パスを返す。会話の的をそこへ移す。
              minutesRelPath: minutesPath || undefined,
              // 読み直しは実際に書き換わったときだけ。判定不能（null）も念のため読み直す。
              bumpUpdated: minutesChanged !== false,
            }
          )
        )
        .catch((e: unknown) =>
          settle({ reply: formatTurnErrorMessage(e instanceof Error ? e.message : String(e)), isError: true, uiMessage: turnErrorUiMessage(e) })
        )
    },
    [patch]
  )

  // 停止ボタンだけがプロセスを止める。応答未着のターンは prompt だけ残す（打ち切りの痕跡）。
  // ファイルの状態は断定しない: SIGKILL なのでモデルが既に当てた Edit は残りうるし、
  // 指紋比較（settle）は走らない。ペインは読み直しの合図として updatedVersion を進める。
  const cancel = useCallback<MinutesCorrectChatContextType["cancel"]>(
    (key) => {
      const id = conversationId(key)
      runsRef.current[id]?.cancel()
      delete runsRef.current[id]
      patch(id, (cur) => ({
        ...cur,
        thinking: false,
        activity: undefined,
        turnStartedAt: undefined,
        updatedVersion: cur.updatedVersion + 1,
      }))
    },
    [patch]
  )

  // 次のターンが使う場所を更新する。実行中のターンには開始時のパスがすでに渡っている。
  const relocate = useCallback<MinutesCorrectChatContextType["relocate"]>(
    (key, from, to) => {
      const id = conversationId(key)
      patch(id, (cur) => (cur.minutesRelPath !== from ? cur : { ...cur, minutesRelPath: to }))
    },
    [patch]
  )

  const value = useMemo<MinutesCorrectChatContextType>(() => ({ chats, send, cancel, relocate }), [chats, send, cancel, relocate])

  return <MinutesCorrectChatContext.Provider value={value}>{children}</MinutesCorrectChatContext.Provider>
}
