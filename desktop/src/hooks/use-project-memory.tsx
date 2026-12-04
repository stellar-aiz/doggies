import { useEffect, useState } from "react"
import { translate as uiT } from "@/lib/i18n"
import type { DocSaveState } from "@/components/ai-agent/markdown-doc"
import type { ProjectFile, ProjectFileStatus } from "@/hooks/use-project-file"
import { deleteProjectMemory, ProjectMemoryError, readProjectMemory, writeProjectMemory } from "@/lib/project-memory"
import { REPO_ROOT } from "@/lib/repoRoot"

// 共有メモリ 1 件の本文の所有者（#3079）。useProjectFile と同じ形（主体を state に同梱し、
// read → draft → 版つき save）で、読み書きの経路だけを犬と共通の保存処理に差し替える。
// 版は読んだときの sha256。保存・削除はその版のままのときだけ通る（犬が書き換えていたら拒否）。

type State = {
  key: string | null
  status: ProjectFileStatus
  text: string
  draft: string | null
  version: string | null
  saveState: DocSaveState
  readError: string | null
}

const initialState = (key: string | null): State => ({
  key, status: "loading", text: "", draft: null, version: null, saveState: { status: "idle" }, readError: null,
})

/** 保存処理の拒否理由を利用者の言葉にする。知らない理由は名前のまま出す（丸めない）。 */
export function memoryFailureMessage(error: unknown): string {
  const reason = error instanceof ProjectMemoryError ? error.reason : error instanceof Error ? error.message : String(error)
  switch (reason) {
    case "conflict":
      return uiT("編集中に記憶が変更されたため保存できません。下書きは残っています。")
    case "busy":
      return uiT("ほかの処理が記憶を書き込み中です。少し待ってからもう一度保存してください。")
    case "metadata_preservation_required":
      return uiT("冒頭の設定（--- で囲まれた部分）にある既存の項目は消したり変えたりできません。説明（description）と本文は直せます。")
    case "file_too_large":
      return uiT("記憶が大きすぎるため保存できません。")
    default:
      return uiT("記憶を更新できませんでした（{{reason}}）", { reason })
  }
}

export type ProjectMemoryFile = ProjectFile & {
  readError: string | null
  /** 読んだ版のまま消す。消せなければ利用者向けの文言で reject する。 */
  remove?: () => Promise<void>
}

export function useProjectMemory(projectDir: string, path: string): ProjectMemoryFile {
  const key = `${projectDir}::${path}`
  const [st, setSt] = useState<State>(() => initialState(key))
  const reset = st.key === key ? null : initialState(key)
  if (reset) setSt(reset)
  const state = reset ?? st

  useEffect(() => {
    let cancelled = false
    readProjectMemory(REPO_ROOT, projectDir, path)
      .then(({ text, version }) => {
        if (!cancelled) setSt((prev) => (prev.key !== key ? prev : {
          ...prev, status: version === "missing" ? "missing" : "ready", text, version,
        }))
      })
      .catch((error: unknown) => {
        const reason = error instanceof ProjectMemoryError ? error.reason : "transport_error"
        if (!cancelled) setSt((prev) => (prev.key !== key ? prev : { ...prev, status: "error", readError: reason }))
      })
    return () => {
      cancelled = true
    }
  }, [key, projectDir, path])

  const value = state.draft ?? state.text

  const onChange = (md: string) => {
    setSt((prev) => ({
      ...prev,
      draft: md,
      saveState: prev.saveState.status === "idle" || prev.saveState.status === "saving" ? prev.saveState : { status: "idle" },
    }))
  }

  const save = () => {
    if (state.status !== "ready" || !state.version || state.saveState.status === "saving") return
    const contents = value
    setSt((prev) => (prev.key !== key ? prev : { ...prev, saveState: { status: "saving" } }))
    writeProjectMemory(REPO_ROOT, projectDir, path, state.version, contents)
      .then((version) => {
        setSt((prev) => {
          if (prev.key !== key) return prev
          const settled = prev.draft === null || prev.draft === contents
          return {
            ...prev, text: contents, version,
            // 保存待ちに追記された内容は、書き込み完了後も未保存のまま保持する。
            draft: settled ? null : prev.draft,
            saveState: { status: settled ? "saved" : "idle" },
          }
        })
      })
      .catch((error: unknown) => {
        setSt((prev) => (prev.key !== key ? prev : { ...prev, saveState: { status: "error", error: memoryFailureMessage(error) } }))
      })
  }

  const version = state.version
  return {
    status: state.status,
    readError: state.readError,
    text: state.text,
    draft: state.draft,
    value,
    onChange,
    onSave: state.status === "ready" ? save : undefined,
    saveState: state.saveState,
    remove: state.status === "ready" && version
      ? () => deleteProjectMemory(REPO_ROOT, projectDir, path, version).catch((error: unknown) => {
        throw new Error(error instanceof ProjectMemoryError && error.reason === "conflict"
          ? uiT("記憶が変更されたため削除できません。開き直して確かめてください。")
          : memoryFailureMessage(error))
      })
      : undefined,
  }
}
