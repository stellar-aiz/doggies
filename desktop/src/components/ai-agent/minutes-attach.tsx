import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useState } from "react"
import { CheckSquare, Square, Eye, FileText } from "lucide-react"
import { Button } from "@/components/ui/button"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { useLauncherFocus } from "@/components/ai-agent/launcher-focus"
import { useActiveProject } from "@/components/layout"
import { listMinutes, type MinutesEntry } from "@/lib/project-files"
import { REPO_ROOT } from "@/lib/repoRoot"
import { cn } from "@/lib/utils"

// 分析系の入口カードに埋め込む「議事録を添付（任意）」セクション（#1134）。
// 仕事の流れは分析起点で、議事録は文脈の添付物 — という J5 の設計判断に従い、
// 議事録起点の単体入口は持たず、分析入口から shepherd の議事録
// （`1_Communication/Minutes/*.md`）を新しい順に一覧して複数選択させる（右ツリーを自力で
// 辿らせない）。各候補は目のアイコンから本文をプレビューできる。選択状態は親
// （submit 時に extraPaths として送る側）が持つ。
// 応答ブロック実体は対応する page を持たないため、page 相当のコントローラとして
// lib の一覧 I/O（listMinutes）を呼ぶ（desktop 層責務の例外規定）。
export function MinutesAttach({
  selected,
  onToggle,
  focusFirst = false,
}: {
  selected: string[]
  onToggle: (relPath: string) => void
  // このセクションが親カードの「最初の選択項目」か（#1925）。立てた親でだけ、ランチャーを
  // 開いたときのフォーカスが先頭の議事録へ移る。前に入力欄を持つ親は
  // 立てない（フォーカス先はそちらの入力欄）。
  focusFirst?: boolean
}) {
  useUiTranslation()
  const activeProject = useActiveProject()
  const projectDir = activeProject?.path
  // null = 読み込み中。読み込み後は必ず配列（失敗時は空配列 + error 表示）。
  const [entries, setEntries] = useState<MinutesEntry[] | null>(null)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const [preview, setPreview] = useState<string | null>(null)
  // 一覧は非同期に届くので、届くまでフォーカスを移さない（0 件なら移す先が無いので移さない）。
  const focusRef = useLauncherFocus<HTMLButtonElement>(focusFirst && entries !== null && entries.length > 0)

  useEffect(() => {
    // projectDir 無しは親カード側の前提（プロジェクト選択済み）が崩れているだけなので何もしない。
    if (!projectDir) return
    let cancelled = false
    listMinutes({ repoRoot: REPO_ROOT, projectDir })
      .then((list) => {
        if (cancelled) return
        setEntries(list)
      })
      .catch((e: unknown) => {
        if (cancelled) return
        setEntries([])
        setError(errorUiMessage(e))
      })
    return () => {
      cancelled = true
    }
  }, [projectDir])

  return (
    <div className="space-y-2">
      <p className="text-sm text-foreground">
        {uiT("議事録を添付できます（任意）。会議の議論を文脈として渡します。")}</p>
      {entries === null ? (
        <p className="text-xs text-muted-foreground">{uiT("議事録を探しています…")}</p>
      ) : error ? (
        <p className="text-xs text-muted-foreground">{uiT("議事録の一覧を取得できませんでした:") + " "}{renderUiMessage(error)}</p>
      ) : entries.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          {uiT("議事録はまだありません。情報収集AI（シェパード）で会議を記録すると")}{" "}
          <code className="rounded bg-muted px-1 py-0.5 text-xs">1_Communication/Minutes</code>{" "}
          {uiT("に議事録が作られます。")}</p>
      ) : (
        <div className="flex max-h-44 flex-col gap-1.5 overflow-y-auto pr-1">
          {entries.map((m, index) => {
            const active = selected.includes(m.relPath)
            return (
              <div
                key={m.relPath}
                className={cn(
                  "flex items-center gap-1 rounded-lg border pr-2",
                  active ? "border-primary bg-accent" : "border-border hover:bg-accent/50"
                )}
              >
                {/* 行本体＝選択トグル */}
                <button
                  type="button"
                  ref={index === 0 ? focusRef : undefined}
                  onClick={() => onToggle(m.relPath)}
                  aria-pressed={active}
                  className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2 text-left"
                >
                  {active ? (
                    <CheckSquare className="size-4 shrink-0 text-primary" />
                  ) : (
                    <Square className="size-4 shrink-0 text-muted-foreground" />
                  )}
                  <span className="flex min-w-0 items-center gap-1.5 text-sm text-foreground">
                    <FileText className="size-3.5 shrink-0 text-muted-foreground" />
                    <span className="truncate">{m.name}</span>
                  </span>
                </button>

                {/* 本文プレビュー */}
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={uiT("{{value0}} をプレビュー", { value0: m.name })}
                  onClick={() => setPreview(m.relPath)}
                  className="shrink-0 text-muted-foreground hover:text-foreground"
                >
                  <Eye className="size-4" />
                </Button>
              </div>
            )
          })}
        </div>
      )}

      {projectDir && preview !== null && (
        <MarkdownPreviewDialog projectDir={projectDir} relPath={preview} open readOnly
          source="minutes-attach" onOpenChange={(open) => !open && setPreview(null)} />
      )}
    </div>
  )
}
