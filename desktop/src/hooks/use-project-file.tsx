import { useEffect, useState } from "react"
import { translate as uiT } from "@/lib/i18n"
import type { DocSaveState, MarkdownDocBody } from "@/components/ai-agent/markdown-doc"
import { fileFailure, readProjectFileForEdit, writeProjectFile, type ExpectedFile } from "@/lib/project-files"
import { appendAppLog } from "@/lib/app-log"

// project 配下の .md 1 枚の「本文」の唯一の所有者（#1918）。
//
// これを置く前は、1 枚の .md の本文が 3 箇所（ディスク / 呼び出し側の読み込みコピー /
// MarkdownDoc の編集コピー）に散り、誰が正本でズレたらどちらが勝つのかを決めている場所が
// 無かった。結果 10 個の呼び出し側がそれぞれ「読む → 保持する → 書き戻す」を手書きし、
// ズレ対策も key・条件マウント・applySaved 等に分岐した。文脈のメンテはその無対策版で、
// 開き直すと保存前の本文が編集欄に戻り、別プロジェクトの charter を上書きしていた。
//
// 要点は **主体（projectDir + relPath）を state に同梱する**こと。「呼び出し側が主体の
// 変化に気づいて reset する / key を書く」設計は全箇所で忘れうるが、identity を所有者側に
// 持たせれば忘れる余地が構造的に消える。
//
// provider ではなく hook にする理由: ListenSessionProvider（#1212）/ MinutesJobProvider（#1655）/
// DobermanChatProvider（#1947。旧 ReframeChatProvider #1872）を provider にしたのは「view より長い寿命を持つ走行中プロセス」を
// 守るためで、ファイル本文にその寿命は無い（正本はディスク）。未保存 draft が画面を閉じると
// 消えるのは ProjectSettingsDialog（#1434「閉じたらフォームを破棄する」）と揃う。

/** ディスクからの読み取り状態。主体が未確定（projectDir / relPath 無し）も loading として扱う。 */
export type ProjectFileStatus = "loading" | "ready" | "missing" | "error"

export type ProjectFile = MarkdownDocBody & {
  status: ProjectFileStatus
  /** ディスクの本文（最後に読んだ / 書いた内容）。 */
  text: string
  /** 未保存の編集。null = 編集していない。 */
  draft: string | null
}

type State = {
  /** 主体の identity。`projectDir::relPath`。どちらかが未確定なら null。 */
  key: string | null
  status: ProjectFileStatus
  text: string
  draft: string | null
  expected: ExpectedFile | null
  saveState: DocSaveState
}

// applog の target 名。Rust の fsread::target_label と同じ表（#3731）。
const CONTEXT_TARGETS: Record<string, string> = {
  "0_KeyContext/charter.md": "charter",
  "0_KeyContext/stakeholders.md": "stakeholders",
  "0_KeyContext/history.md": "history",
}

const initialState = (key: string | null): State => ({
  key,
  status: "loading",
  text: "",
  draft: null,
  expected: null,
  saveState: { status: "idle" },
})

/**
 * `projectDir` 配下の `relPath` の本文を所有する。
 *
 * 返り値は MarkdownDoc の本文 props（`value` / `onChange` / `onSave` / `saveState`）を含むので
 * `<MarkdownDoc filename={…} {...useProjectFile(dir, rel)} />` とスプレッドで渡せる。
 *
 * `relPath` は未確定（undefined）を許す。走査で後から決まる呼び出し側（ルーチンの指示書 /
 * 実行レポート）と、そのターンが触らなかった側のパスを持たない呼び出し側があるため。未確定の間は読まず、保存もさせない（projectDir 未確定と同じ扱い）。
 *
 * `reloadKey` は「外から書き換わったかもしれない」の合図。値が変わると読み直す
 * （犬のターンが settle した等）。**編集中（draft あり）は表示を上書きしない**
 * ＝ 書きかけを消さずにディスクの正本だけ更新する。imperative な reload を返さないのは、
 * 呼び出し側の再読込契機が state 遷移（thinking の false→true→false）で effect 形になり、
 * effect 本体から setState を呼ぶ形（react-hooks/set-state-in-effect）を避けたいため。
 */
export function useProjectFile(
  projectDir: string | undefined,
  relPath: string | undefined,
  reloadKey?: unknown
): ProjectFile {
  const key = projectDir && relPath ? `${projectDir}::${relPath}` : null
  const [st, setSt] = useState<State>(() => initialState(key))

  // 主体が変わったら前のファイルの本文・draft・保存スタンプを持ち越さない。effect ではなく
  // render 中の state 調整パターンで畳む（shepherd-pane.tsx の projectPath 切替と同じ流儀。
  // react-hooks/set-state-in-effect を踏まない）。この render も畳んだ後の state で描く。
  const reset = st.key === key ? null : initialState(key)
  if (reset) setSt(reset)
  const state = reset ?? st

  useEffect(() => {
    if (!projectDir || !relPath) return
    let cancelled = false
    readProjectFileForEdit(projectDir, relPath)
      .then((result) => {
        // 読み直しは text（ディスクの正本）だけを更新する。draft は温存し、書きかけを消さない。
        if (!cancelled) setSt((prev) => (prev.key !== key ? prev : {
          ...prev, status: result.status, text: result.status === "ready" ? result.text : "",
        }))
      })
      .catch((error: unknown) => {
        const failure = fileFailure(error)
        // Rust に届いた失敗は command 側が記録する。IPC 自体の拒否だけをここで補う。
        if (failure.kind === "unknown") {
          const kind = failure.message.includes("not allowed. Command not found") ? "command_unavailable" : "invoke"
          const target = CONTEXT_TARGETS[relPath] ?? "other"
          void appendAppLog(`project_file action=read outcome=failed kind=${kind} target=${target} entry=desktop_editor`).catch(() => {})
        }
        if (!cancelled) setSt((prev) => (prev.key !== key ? prev : { ...prev, status: "error" }))
      })
    return () => {
      cancelled = true
    }
  }, [key, projectDir, relPath, reloadKey])

  const value = state.draft ?? state.text

  const onChange = (md: string) => {
    setSt((prev) => ({
      ...prev,
      draft: md,
      expected: prev.expected ?? (prev.status === "missing" ? { status: "missing" } : { status: "ready", text: prev.text }),
      // 保存後に編集し直したら「保存」に戻す（saved/error のスタンプを消す）。
      saveState:
        prev.saveState.status === "idle" || prev.saveState.status === "saving"
          ? prev.saveState
          : { status: "idle" },
    }))
  }

  const save = () => {
    if (!projectDir || !relPath || !["ready", "missing"].includes(state.status) || state.saveState.status === "saving") return
    // いま画面に出ている本文を、いま開いているプロジェクトのファイルへ書く。
    const contents = value
    setSt((prev) => (prev.key !== key ? prev : { ...prev, saveState: { status: "saving" } }))
    const expected = state.expected ?? (state.status === "missing" ? { status: "missing" } as const : { status: "ready", text: state.text } as const)
    writeProjectFile(projectDir, relPath, contents, expected)
      .then(() => {
        // 書けた内容を text へ同期し draft を畳む。以降の再読込・再マウントは保存後の本文で始まる。
        setSt((prev) =>
          prev.key !== key ? prev : {
            ...prev,
            text: contents,
            status: "ready",
            expected: prev.draft === null || prev.draft === contents ? null : { status: "ready", text: contents },
            // 保存待ちに追記された内容は、書き込み完了後も未保存のまま保持する。
            draft: prev.draft === null || prev.draft === contents ? null : prev.draft,
            saveState: { status: prev.draft === null || prev.draft === contents ? "saved" : "idle" },
          }
        )
      })
      .catch((e: unknown) => {
        const failure = fileFailure(e)
        setSt((prev) =>
          prev.key !== key
            ? prev
            : { ...prev, saveState: { status: "error", error: failure.kind === "conflict"
              ? uiT("編集中にファイルが変更されたため保存できません。下書きは残っています。") : failure.message } }
        )
      })
  }

  return {
    status: state.status,
    text: state.text,
    draft: state.draft,
    value,
    onChange,
    // 保存先が無い（主体が未確定）なら編集させない（#1466 の「保存できない表示では
    // 編集させない」を MarkdownDoc 側の契約のまま満たす）。
    onSave: key && (state.status === "ready" || state.status === "missing") ? save : undefined,
    saveState: state.saveState,
  }
}
