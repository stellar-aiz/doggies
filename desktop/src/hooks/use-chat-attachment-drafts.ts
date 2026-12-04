import { useCallback, useState } from "react"
import type { AttachmentControls } from "@/components/ai-agent/chat-attachment-controls"
import { appendAppLog } from "@/lib/app-log"
import { attachmentFailureCode, attachmentName, checkDraftLimit, importAttachment, type DraftAttachment } from "@/lib/chat-attachments"

const NO_ENTRIES: DraftAttachment[] = []

const log = (line: string) => { void appendAppLog(`[chat_attachment] ${line}`).catch(() => {}) }

/**
 * 取り込み中の添付（貼り付け・ファイル選択・ドロップ）を下書きとして持つ。犬に依存しない（#3357）。
 * 下書きは呼び出し側が決める鍵（会話・入口ごと）で分ける。右ツリーの選択を送信に含めるか、
 * 送信の経路、発話の表示は呼び出し側が持つ。
 */
export function useChatAttachmentDrafts(projectDir: string | undefined, enabled: boolean) {
  const [drafts, setDrafts] = useState<Record<string, DraftAttachment[]>>({})

  const entries = (key: string) => drafts[key] ?? NO_ENTRIES

  // 消した後に届いた保存結果は捨てる（下書きが無ければ prev を返す）。
  const settle = (key: string, id: string, patch: Partial<DraftAttachment>) => {
    setDrafts((prev) => prev[key] ? { ...prev, [key]: prev[key].map((item) => item.id === id && item.file ? { ...item, ...patch } as DraftAttachment : item) } : prev)
  }

  const save = (key: string, dir: string, id: string, file: File, draftCount: number, draftBytes: number) => {
    void importAttachment(dir, id, file, draftCount, draftBytes).then((saved) => {
      settle(key, id, { status: "saved", saved })
      log(`status=saved import_id=${id} bytes=${saved.bytes}`)
    }).catch((error: unknown) => {
      settle(key, id, { status: "error", error: error instanceof Error ? error.message : String(error) })
      log(`status=failed import_id=${id} reason=${attachmentFailureCode(error)}`)
    })
  }

  // 入口で拒否した項目も、保存失敗と同じ下書きで表示・解除・送信抑止する。
  const reject = (key: string, source: File | string, error: unknown) => {
    if (!enabled || !projectDir) return
    const message = error instanceof Error ? error.message : String(error)
    const entry: DraftAttachment = {
      id: crypto.randomUUID(), status: "error", error: message,
      ...(typeof source === "string" ? { file: null, name: source } : { file: source }),
    }
    log(`status=refused reason=${attachmentFailureCode(error)}`)
    setDrafts((prev) => ({ ...prev, [key]: [...(prev[key] ?? []), entry] }))
  }

  const addFiles = (key: string, files: File[]) => {
    if (!enabled || !projectDir || files.length === 0) return
    const current = drafts[key] ?? []
    try {
      checkDraftLimit(current, files)
      files.forEach(attachmentName)
    } catch (error) {
      reject(key, files[0], error)
      return
    }
    const added = files.map((file) => ({ id: crypto.randomUUID(), file, status: "pending" as const }))
    const active = current.filter((entry) => entry.status !== "error")
    const draftCount = active.length + files.length
    const draftBytes = [...active.map((entry) => entry.file), ...files].reduce((sum, file) => sum + (file?.size ?? 0), 0)
    setDrafts((prev) => ({ ...prev, [key]: [...(prev[key] ?? []), ...added] }))
    for (const entry of added) save(key, projectDir, entry.id, entry.file, draftCount, draftBytes)
  }

  const retry = (key: string, entry: DraftAttachment) => {
    if (!projectDir || !entry.file) return
    const active = (drafts[key] ?? []).filter((item) => item.status !== "error" || item.id === entry.id)
    const draftBytes = active.reduce((sum, item) => sum + (item.file?.size ?? 0), 0)
    settle(key, entry.id, { status: "pending", error: undefined })
    save(key, projectDir, entry.id, entry.file, active.length, draftBytes)
  }

  const controls = (key: string): AttachmentControls => {
    const list = drafts[key] ?? NO_ENTRIES
    return {
      entries: list,
      unready: list.some((entry) => entry.status !== "saved"),
      addFiles: (files) => addFiles(key, files),
      reject: (name, reason) => reject(key, name, reason),
      retry: (entry) => retry(key, entry),
      remove: (entry) => {
        setDrafts((prev) => prev[key] ? { ...prev, [key]: prev[key].filter((item) => item.id !== entry.id) } : prev)
        log(`status=detached import_id=${entry.id}`)
      },
    }
  }

  /** 送信・取りやめで下書きを手放す。送った項目は attached、外した項目は detached として残す。送信の callback の依存に入るので参照を固定する。 */
  const release = useCallback((key: string, { attached, detached = [] }: { attached: { id: string }[]; detached?: { id: string }[] }) => {
    setDrafts((prev) => { if (!(key in prev)) return prev; const next = { ...prev }; delete next[key]; return next })
    for (const entry of attached) log(`status=attached import_id=${entry.id}`)
    for (const entry of detached) log(`status=detached import_id=${entry.id}`)
  }, [])

  /** 会話の削除などで、記録を残さずに下書きを捨てる。 */
  const discard = (match: (key: string) => boolean) => {
    setDrafts((prev) => Object.keys(prev).some(match) ? Object.fromEntries(Object.entries(prev).filter(([key]) => !match(key))) : prev)
  }

  return { entries, controls, release, discard }
}
