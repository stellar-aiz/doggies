import { ScrollViewport } from "@/components/ui/pane"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useCallback, useEffect, useState } from "react"
import { ChatComposer } from "@/components/ai-agent/chat-composer"
import { ReplyFrame, UserBubble, UserTurnRow } from "@/components/ai-agent/chat-turn"
import { ChangeNote, StatusNote } from "@/components/ai-agent/status-note"
import { ThinkingIndicator } from "@/components/ai-agent/thinking-indicator"
import { TurnReply } from "@/components/ai-agent/turn-error-notice"
import { useChatSurface } from "@/hooks/use-chat-surface"
import { conversationId, useMinutesCorrectChat, type MinutesCorrectTurn } from "@/hooks/useMinutesCorrectChat"

// 議事録メンテ（#1277）: シェパードとのチャットで開いている議事録 1 本を対話更新する。
// 議事録ダイアログ（shepherd-pane.tsx）の本文の横に置く独立コンポーネント（#3106）。
// 欄の高さいっぱいを会話履歴に使い、入力欄は会話の有無に依らず欄の下端に置く。
//
// **会話状態と実行の寿命は MinutesCorrectChatProvider が持つ**（#1999）。本コンポーネントは
// 購読して描画し、送信・停止を要求するだけで、アンマウントで犬を止めない。議事録を閉じても・
// 別の議事録を開いても・プロジェクトを切り替えても・会議を始めても走行中ターンは生き続け、
// 戻れば会話と結果が復元される。
//
// 会話の identity は projectDir + chatKey（開いた時点の相対パス）。議事録の現在パスでは
// ないのは、リネーム（#1463）でパスが動いても会話は続くからである。
//
// ファイル本文の読み直しは親（shepherd-pane = page 相当コントローラ）が
// `chat.updatedVersion` を見て行う（本文の所有者は useProjectFile、#1919）。

// 会話が無いときに描く空のターン列。**毎 render で `[]` を作ってはいけない**:
// 下の `beginTurn()` の effect が turns を依存に取るため、識別子が毎回変わると
// 「effect → setState → render → 新しい `[]` → effect」の無限ループになる（実際に踏んだ）。
const NO_TURNS: readonly MinutesCorrectTurn[] = []

export function MinutesCorrectChat({
  projectDir,
  minutesRelPath,
  chatKey,
  blocked = false,
}: {
  projectDir: string
  /** 編集対象の議事録のプロジェクト相対パス（`1_Communication/Minutes/YYYYMMDD_*.md`）。 */
  minutesRelPath: string
  /**
   * この会話の identity（開いた時点の相対パス）。リネーム（#1463）では変わらない。
   * provider の会話キーと、CLI の `--conversation-key`（#1998）に渡る。
   */
  chatKey: string
  /** 本文を読めていない（移動・削除・読み取り失敗）間は依頼を送らせない（#3636）。旧パスへの修正で新しいファイルを作らない。 */
  blocked?: boolean
}) {
  useUiTranslation()
  const { chats, send, cancel } = useMinutesCorrectChat()
  const chat = chats[conversationId({ projectDir, chatKey })]
  const turns = chat?.turns ?? NO_TURNS
  const thinking = chat?.thinking ?? false
  const [input, setInput] = useState("")
  // スクロール契約は全犬共通（#1416）。末尾追従だが、遡って読んでいる間は引き戻さない。
  const { scrollRef, anchorRef, beginTurn } = useChatSurface({ anchor: "bottom" })

  useEffect(() => {
    beginTurn()
  }, [turns, thinking, beginTurn])

  const submit = useCallback(
    (text: string) => {
      const prompt = text.trim()
      if (!prompt || thinking || blocked) return
      setInput("")
      send({
        projectDir,
        chatKey,
        // 会話が持つ現在パス（リネーム追随済み）を優先し、初回だけ親の選択を種にする。
        minutesRelPath: chat?.minutesRelPath ?? minutesRelPath,
        prompt,
        resumeSessionId: chat?.sessionId,
      })
    },
    [blocked, chat?.minutesRelPath, chat?.sessionId, chatKey, minutesRelPath, projectDir, send, thinking]
  )

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      {turns.length > 0 || thinking ? (
        <ScrollViewport ref={scrollRef} className="flex flex-col gap-3">
          {turns.map((t) => (
            <div key={t.id} className="space-y-3">
              <UserTurnRow>
                <UserBubble>{t.prompt}</UserBubble>
              </UserTurnRow>
              {t.reply && (
                <ReplyFrame className="space-y-1.5">
                  <TurnReply text={t.reply} uiMessage={t.uiMessage} isError={t.isError} projectDir={projectDir} />
                  {t.changed !== undefined && (
                    <ChangeNote
                      changed={t.changed}
                      changedText={uiT("議事録を更新しました")}
                      unchangedText={uiT("ファイルの変更はありません（未反映）")}
                      unknownText={uiT("更新の有無を確認できませんでした")}
                    />
                  )}
                </ReplyFrame>
              )}
              {/* 停止したターン（応答未着のまま走行が畳まれた）。ファイルの状態は断定しない:
                  停止は SIGKILL なので、モデルが既に当てた編集は残りうる（#1999）。 */}
              {!t.reply && !thinking && (
                <StatusNote tone="muted" role="status" className="px-2">{uiT("停止しました（途中まで反映された可能性があります）")}</StatusNote>
              )}
            </div>
          ))}
          {thinking && <ThinkingIndicator activity={chat?.activity} startedAt={chat?.turnStartedAt} />}
          {/* 末尾追従の着地点（#1416） */}
          <div ref={anchorRef} />
        </ScrollViewport>
      ) : (
        <div className="flex-1" />
      )}
      <ChatComposer
        value={input}
        onValueChange={setInput}
        onSubmit={() => submit(input)}
        placeholder={uiT("シェパードに議事録の修正を依頼… (Enter で送信)")}
        size="compact"
        busy={thinking}
        onStop={() => cancel({ projectDir, chatKey })}
        sendDisabled={blocked || !input.trim()}
      />
    </div>
  )
}
