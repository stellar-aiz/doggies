import { useEffect, useState } from "react"
import { conversationId, useMinutesCorrectChat } from "./useMinutesCorrectChat"
import { minutesDepth, recordMinutesRail } from "./use-minutes-tree"
import { useProjectFile } from "./use-project-file"
import { findMinutesByName, MinutesSearchIncompleteError, type MinutesEntry } from "@/lib/project-files"
import { basename } from "@/lib/utils"

type MinutesLookupOutcome = "searching" | "resolved" | "ambiguous" | "deleted" | "failed"
const MINUTES_LOOKUP_MESSAGES: Record<MinutesLookupOutcome, string> = {
  searching: "移動した議事録を探しています…",
  resolved: "ファイルを読み込めませんでした。",
  ambiguous: "同じ名前の議事録が複数あります。左の一覧から開き直してください。",
  deleted: "議事録が見つかりません。移動または削除された可能性があります。左の一覧から開き直してください。",
  failed: "議事録の場所を確かめられませんでした。左の一覧を更新してから開き直してください。",
}

// 会話の識別子は改名後も保つ。会話がなければ選んだファイルの場所を使う。
export function useSelectedMinutes(projectPath: string | undefined, refreshMinutesTree: (reason: string) => void) {
  const { chats, cancel, relocate: relocateCorrect } = useMinutesCorrectChat()
  const [selection, setSelection] = useState<{ chatKey: string; fallback: string } | null>(null)
  const [selectedMinutesOpen, setSelectedMinutesOpen] = useState(false)
  const [minutesLookup, setMinutesLookup] = useState<{ key: string; outcome: MinutesLookupOutcome } | null>(null)
  const [minutesReloadKey, setMinutesReloadKey] = useState(0)
  const openedChat = projectPath && selection ? chats[conversationId({ projectDir: projectPath, chatKey: selection.chatKey })] : undefined
  const relPath = openedChat?.minutesRelPath ?? selection?.fallback
  const selectedMinutes = selection && relPath ? { relPath, chatKey: selection.chatKey } : null

  function select(relPath: string, chatKey: string, open: boolean) {
    setSelection({ fallback: relPath, chatKey })
    setSelectedMinutesOpen(open)
    setMinutesLookup(null)
  }
  function openMinutes(entry: MinutesEntry) {
    const prefix = projectPath + "::"
    const saved = Object.entries(chats).find(([id, chat]) => id.startsWith(prefix) && chat.minutesRelPath === entry.relPath && chat.sessionId)
    select(entry.relPath, saved ? saved[0].slice(prefix.length) : entry.relPath, true)
  }
  function resume(chatKey: string, requireChat: boolean) {
    const chat = projectPath && chats[conversationId({ projectDir: projectPath, chatKey })]
    if (requireChat && !chat) { close(); return }
    select(chat ? chat.minutesRelPath : chatKey, chatKey, true)
  }
  function close() { setSelectedMinutesOpen(false); setMinutesLookup(null) }
  function clear() { close(); setSelection(null) }

  const version = openedChat?.updatedVersion
  const [observed, setObserved] = useState({ projectPath, chatKey: selection?.chatKey, version, relPath })
  if (observed.projectPath !== projectPath || observed.chatKey !== selection?.chatKey || observed.version !== version || observed.relPath !== relPath) {
    setObserved({ projectPath, chatKey: selection?.chatKey, version, relPath })
    if (observed.projectPath === projectPath && observed.chatKey === selection?.chatKey && observed.version !== undefined && observed.version !== version) {
      if (observed.relPath !== relPath) refreshMinutesTree("correction_rename")
      else setMinutesReloadKey(k => k + 1)
    }
  }
  const minutesFile = useProjectFile(selectedMinutesOpen && selectedMinutes ? projectPath : undefined, selectedMinutes?.relPath, minutesReloadKey)
  // 一覧を読んだ後に議事録が動いていた（開いたパスが不在）ときだけ、Minutes の中で同じ名前を探す。
  // 一意なら移った先を開き直し、修正の会話の的も寄せる。複数・0 件・読めないなら開かず、選び直してもらう。
  const selectedMinutesKey = projectPath && selectedMinutes ? `${projectPath}::${selectedMinutes.relPath}` : null
  const lookup = minutesLookup && minutesLookup.key === selectedMinutesKey ? minutesLookup.outcome : null
  if (selectedMinutesKey && selectedMinutesOpen && minutesFile.status === "missing" && lookup === null) {
    setMinutesLookup({ key: selectedMinutesKey, outcome: "searching" })
  }
  const lookupFrom = selectedMinutesOpen && lookup === "searching" ? selectedMinutes?.relPath : undefined
  const lookupChatKey = selectedMinutes?.chatKey
  useEffect(() => {
    if (!projectPath || !lookupFrom || !lookupChatKey) return
    let cancelled = false
    const key = `${projectPath}::${lookupFrom}`
    const fromDepth = minutesDepth(lookupFrom.slice(0, lookupFrom.lastIndexOf("/")))
    findMinutesByName(projectPath, basename(lookupFrom))
      .then((found) => {
        if (cancelled) return
        if (found.length === 1) {
          const to = found[0]
          recordMinutesRail(`resolve outcome=resolved candidates=1 from_depth=${fromDepth} to_depth=${minutesDepth(to.relPath.slice(0, to.relPath.lastIndexOf("/")))}`)
          relocateCorrect({ projectDir: projectPath, chatKey: lookupChatKey }, lookupFrom, to.relPath)
          setSelection(prev => prev?.chatKey === lookupChatKey ? { ...prev, fallback: to.relPath } : prev)
          // 同じパスに戻っていた（探している間に戻された）なら、主体が変わらないので読み直しの合図を出す。
          // 探索はこの選択では終える（読み直しても不在なら探し続けない）。
          if (to.relPath === lookupFrom) {
            setMinutesReloadKey((k) => k + 1)
            setMinutesLookup((prev) => (prev?.key === key ? { key, outcome: "resolved" } : prev))
          }
        } else {
          const outcome = found.length === 0 ? "deleted" : "ambiguous"
          recordMinutesRail(`resolve outcome=${outcome} candidates=${found.length} from_depth=${fromDepth}`)
          setMinutesLookup((prev) => (prev?.key === key ? { key, outcome } : prev))
        }
        refreshMinutesTree("resolve")
      })
      .catch((error: unknown) => {
        if (cancelled) return
        // 一覧の失敗は listProjectDir の kind、上限での打ち切りはその理由（depth_limit / folder_limit）を残す。
        const kind = error instanceof MinutesSearchIncompleteError ? error.reason
          : error instanceof Error && "kind" in error && typeof error.kind === "string" ? error.kind : "ipc"
        recordMinutesRail(`resolve outcome=failed kind=${kind} from_depth=${fromDepth}`)
        setMinutesLookup((prev) => (prev?.key === key ? { key, outcome: "failed" } : prev))
        refreshMinutesTree("resolve")
      })
    return () => {
      cancelled = true
    }
  }, [projectPath, lookupFrom, lookupChatKey, relocateCorrect, refreshMinutesTree])
  const preview = projectPath && selectedMinutesOpen && selectedMinutes ? {
    projectDir: projectPath, relPath: selectedMinutes.relPath, file: minutesFile,
    missingMessage: lookup ? MINUTES_LOOKUP_MESSAGES[lookup] : undefined,
    correction: { projectDir: projectPath, minutesRelPath: selectedMinutes.relPath, chatKey: selectedMinutes.chatKey, blocked: minutesFile.status !== "ready" },
    cancel: () => cancel({ projectDir: projectPath, chatKey: selectedMinutes.chatKey }),
  } : null
  return { selectedMinutes, preview, openedChat, openMinutes, resume, close, clear, selectGenerated: (path: string) => select(path, path, false) }
}
