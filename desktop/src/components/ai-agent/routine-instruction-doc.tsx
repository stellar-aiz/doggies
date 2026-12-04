import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useState } from "react"
import { Paperclip, Play } from "lucide-react"
import { Button } from "@/components/ui/button"
import { ProjectFileDoc } from "@/components/ai-agent/project-file-doc"
import { MinutesAttach } from "@/components/ai-agent/minutes-attach"
import { SelectedPathChips } from "@/components/ai-agent/selected-path-chips"
import { useActiveProject, useSelectedPaths } from "@/components/layout"
import { useProjectFile } from "@/hooks/use-project-file"
import { EmptyNote, LoadingNote } from "@/components/ai-agent/doc-note"
import { ChatAttachmentChips, ChatAttachmentPicker } from "@/components/ai-agent/chat-attachment-controls"
import { useLauncherAttachments } from "@/components/ai-agent/launcher-attachments"

// 作業支援AI「ルーチン業務の実行」の指示書ドキュメント（#1160 = #1132 J7）。指示書はルーチンの定義
// `3_Work/Routine/{routine_name}/SKILL.md`（#3381）。
// MarkdownDoc カードで描画し、その下にインプット収集セクション
// （議事録添付 + 右ツリー案内）を置いてから「ルーチンを実行」ボタンを出す（#1139）。
//
// 到達経路は folder-picker の「この指示書で実行」だけで、path を明示指定して silent 描画する。
// ルーチンの作成（`/make-routine`）の後にはこのカードを出さない。作成が何ターン目で終わるかで
// 出たり出なかったりしたため、完了報告の「保存先」のリンクと実行への案内に寄せた（#3389）。
//
// **運ぶのはパスだけ**で、本文の所有者は useProjectFile（#1918 → #1919）。
//
// 実行を押すと、解決した指示書パスを instructionPath として、選んだ議事録を extraPaths として
// 渡す（右ツリー選択は sendText 側で自動合流）。呼び出し側が /run-routine {instructionPath} を送る。
// 実行の結果はこのカードでは描かず、Husky の完了報告の末尾のパスから開く（#1953・#3381）。

// `3_Work/Routine/{routine_name}/SKILL.md` → `{routine_name}`。見出しに使う識別子（#1466）。
const routineNameOf = (relPath: string) => relPath.split("/").slice(-2, -1)[0] ?? relPath

export function RoutineInstructionDoc({
  path,
  request,
  onExecute,
}: {
  path: string
  request?: string
  onExecute?: (instructionPath: string, extraPaths: string[]) => void
}) {
  useUiTranslation()
  const attachments = useLauncherAttachments()
  const activeProject = useActiveProject()
  const projectDir = activeProject?.path
  // 添付する議事録（プロジェクト相対パス、#1134 の MinutesAttach を再利用）。
  const [minutes, setMinutes] = useState<string[]>([])
  // 右ツリーの選択と双方向同期する（チップの ✕ はツリー側の選択解除にもなる）。
  const { paths, toggle } = useSelectedPaths()

  const toggleMinutes = (relPath: string) =>
    setMinutes((prev) => (prev.includes(relPath) ? prev.filter((p) => p !== relPath) : [...prev, relPath]))

  const file = useProjectFile(projectDir, path)
  // 本文が読めた状態。カードと実行導線はこれを満たしたときだけ出す。
  const ready = file.status === "ready"

  return (
    <div className="space-y-3">
      {file.status === "loading" && (
        <LoadingNote>{uiT("指示書を読み込んでいます…")}</LoadingNote>
      )}
      {/* 読み取り失敗（在ったが読めない）は「見つからなかった」に畳む。 */}
      {file.status === "error" && (
        <EmptyNote>
          {uiT("指示書が見つかりませんでした（")}<code className="rounded bg-muted px-1 py-0.5 text-xs">3_Work/Routine/.../SKILL.md</code>
         {" " + uiT("未生成）。「ルーチン業務の実行」から作成してください。")}
        </EmptyNote>
      )}
      {ready && (
        <ProjectFileDoc
          // 見出しはフルパスでなくルーチンの名前（フォルダ名）で示す。候補はどれもファイル名が
          // SKILL.md 固定で、パスのうち識別に効くのはこのセグメントだけ（#1466）。
          filename={`${routineNameOf(path)} / SKILL.md`}
          projectDir={projectDir}
          relPath={path}
        />
      )}
      {ready && onExecute && (
        <div className="rounded-2xl border border-border">
          {/* 見出し */}
          <div className="flex items-center gap-2 border-b border-border px-4 py-2.5 text-sm font-medium text-foreground">
            <Paperclip className="size-4 shrink-0 text-muted-foreground" />
            {uiT("インプットの確認")}</div>

          <div className="space-y-4 px-4 py-3">
            {request?.trim() && <p className="text-sm text-foreground">{uiT("追加依頼:")} {request.trim()}</p>}
            <p className="text-sm text-foreground">
              {uiT("ルーチン業務実行に必要なインプットファイルはありますか？")}</p>

            {/* ① 議事録の添付（任意、#1134 の再利用）。会議の議論を文脈として渡す。
                このカードで最初に触る選択項目なので、開いたときのフォーカス先にする（#1925）。
                文書プレビュー（上の MarkdownDoc）の編集ボタンより入力部分を優先する。 */}
            <MinutesAttach selected={minutes} onToggle={toggleMinutes} focusFirst />

            {/* ② その他のインプットは右ツリーから選ぶ */}
            <div className="space-y-2">
              <p className="text-sm text-foreground">
                {uiT("その他、必要なインプットファイルは右側のフォルダツリーから選んでください。")}</p>
              {paths.length > 0 && <SelectedPathChips paths={paths} onRemove={toggle} />}
              {attachments && <><ChatAttachmentChips controls={attachments} /><ChatAttachmentPicker controls={attachments} /></>}
            </div>

            <div className="flex justify-end">
              <Button onClick={() => onExecute(path, minutes)} disabled={attachments?.unready} className="gap-1.5">
                <Play className="size-4" />
                {uiT("ルーチンを実行")}</Button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
