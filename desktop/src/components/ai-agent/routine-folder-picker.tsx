import { Trans } from "react-i18next"
import { i18n } from "@/lib/i18n"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, useState } from "react"
import { Workflow, Folder, FileText, FilePlus2, Play, CircleDot, Circle, Eye, Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { MarkdownPreviewDialog } from "@/components/markdown-preview-dialog"
import { useLauncherFocus } from "@/components/ai-agent/launcher-focus"
import { useActiveProject } from "@/components/layout"
import { REPO_ROOT } from "@/lib/repoRoot"
import { findRoutineCandidates, type RoutineScan } from "@/lib/routine-artifacts"
import { cn } from "@/lib/utils"
import { Notice } from "@/components/ai-agent/notice"

// files 型ランチャー内のルーチン候補一覧。プロンプトを投げず、決定論的に表示する。
// プロジェクトの 3_Work/Routine/*/SKILL.md を実走査して候補を一覧提示し（medium 思想 = FS が正、
// #1160・#3381）、ユーザーは 1 件を選ぶだけで実行に進める（右ツリーを自力で辿らせない）。
// 各候補は目のアイコンから中身をプレビューでき、そのまま編集・保存もできる（#1466）。
// 指示書がまだ無ければ、その場で作成フローへ分岐する。
// 走査（findRoutineCandidates）が返すのは指示書の在り処だけで、本文の所有者は
// プレビュー 1 枚ごとの useProjectFile（#1918 → #1919）。走査結果に本文の写しを持たない
// ので、保存した内容を候補へ書き戻す同期（旧 applySaved）も要らない。
export function RoutineFolderPicker({
  onRun,
  onCreate,
  embedded = false,
  createDisabled = false,
}: {
  onRun: (path: string) => void
  embedded?: boolean
  createDisabled?: boolean
  onCreate: () => void
}) {
  useUiTranslation()
  const activeProject = useActiveProject()
  const projectDir = activeProject?.path
  // FS 走査結果。undefined = 読込中、RoutineScan = 候補 + 規則に合わない定義（#1389）。
  // setState は effect の同期本体では呼ばず async コールバック内だけで呼ぶ（
  // react-hooks/set-state-in-effect 回避）。projectDir 無しの同期ケースは下の derivation で扱う。
  const [loaded, setLoaded] = useState<RoutineScan | undefined>(undefined)
  // 単一選択。既定で先頭候補（名前の昇順で先頭）を選んだ状態にして「実行」を即活性化する。
  const [selected, setSelected] = useState<string | null>(null)
  const [preview, setPreview] = useState<{ projectDir: string; path: string } | null>(null)

  useEffect(() => {
    if (!projectDir) return
    let cancelled = false
    findRoutineCandidates({ repoRoot: REPO_ROOT, projectDir })
      .then((found) => {
        if (cancelled) return
        setLoaded(found)
        setSelected(found.candidates[0]?.path ?? null)
      })
      .catch(() => {
        if (!cancelled) setLoaded({ candidates: [], misnamed: [] })
      })
    return () => {
      cancelled = true
    }
  }, [projectDir])

  // projectDir 無し → 空、読込中 → undefined、それ以外 → FS 走査結果。
  const scan = !projectDir ? { candidates: [], misnamed: [] } : loaded
  const candidates = scan?.candidates
  const misnamed = scan?.misnamed ?? []
  const current = candidates?.find((c) => c.path === selected) ?? candidates?.[0]
  // 開いたときのフォーカス先は先頭の候補。候補が無ければ共通の自由入力欄を使う。
  // 候補は FS 走査の非同期到着なので、走査が返るまでは移さない（ready = 走査済み）。
  const focusRef = useLauncherFocus<HTMLButtonElement>(candidates !== undefined)

  return (
    <div className={embedded ? "" : "rounded-2xl border border-border"}>
      {/* 見出し */}
      {!embedded && <div className="flex items-center gap-2 border-b border-border px-4 py-2.5 text-sm font-medium text-foreground">
        <Workflow className="size-4 shrink-0 text-muted-foreground" />
        {uiT("ルーチン業務の実行")}</div>}

      <div className={embedded ? "space-y-4" : "space-y-4 px-4 py-3"}>
        {/* ⓪ 規則に合わない定義（フォルダ名の違反・Routine/ 直下の .md）を名指しで警告する（#1389・#3381）。
            候補にはしないが沈黙もしない。 */}
        {misnamed.length > 0 && (
          <Notice>
            <div className="space-y-1.5">
              <p>
                <Trans i18n={i18n} i18nKey="名前が決まりに合わないため候補にできない指示書が {{count}} 件あります。<code>3_Work/Routine/</code> の下に半角英数字と <code>_</code>・<code>-</code> だけの名前のフォルダを作り、その中に <code>SKILL.md</code> として置くと実行できます。" components={{ code: <code className="rounded bg-muted px-1 py-0.5 text-xs" /> }} values={{ count: misnamed.length }} /></p>
              <ul className="space-y-0.5">
                {misnamed.map((path) => (
                  <li key={path} className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <FileText className="size-3 shrink-0" />
                    <span className="truncate">{path}</span>
                  </li>
                ))}
              </ul>
            </div>
          </Notice>
        )}

        {/* ① スキャンで見つかった指示書候補から選択 */}
        {candidates === undefined ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-4 shrink-0 animate-spin" />
            <Trans i18n={i18n} i18nKey="指示書 <code>SKILL.md</code> を探しています…" components={{ code: <code className="rounded bg-muted px-1 py-0.5 text-xs" /> }} /></div>
        ) : candidates.length === 0 ? (
          <div className="space-y-2">
            <p className="text-sm text-foreground">{uiT("実行できる指示書がありません。どんな指示書を作成したいか、上の入力欄に内容を入力してください。")}</p>
            <Button
              onClick={onCreate}
              disabled={createDisabled}
              variant="outline"
              className="gap-1.5"
            >
              <FilePlus2 className="size-4" />
              {uiT("指示書を作成する")}</Button>
          </div>
        ) : (
          <div className="space-y-2">
            <p className="text-sm text-foreground">
              <Trans i18n={i18n} i18nKey="プロジェクトをスキャンして、指示書 <code>SKILL.md</code> を {{count}} 件見つけました。実行する指示書を選んでください。" components={{ code: <code className="rounded bg-muted px-1 py-0.5 text-xs" /> }} values={{ count: candidates.length }} /></p>
            <div className="flex flex-col gap-1.5">
              {candidates.map((c, index) => {
                const active = c.path === (current?.path ?? null)
                return (
                  <div
                    key={c.path}
                    className={cn(
                      "flex items-center gap-1 rounded-lg border pr-2",
                      active ? "border-primary bg-accent" : "border-border hover:bg-accent/50"
                    )}
                  >
                    {/* 行本体＝選択 */}
                    <button
                      type="button"
                      ref={index === 0 ? focusRef : undefined}
                      onClick={() => setSelected(c.path)}
                      aria-pressed={active}
                      className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2 text-left"
                    >
                      {active ? (
                        <CircleDot className="size-4 shrink-0 text-primary" />
                      ) : (
                        <Circle className="size-4 shrink-0 text-muted-foreground" />
                      )}
                      {/* 識別に効くのはルーチンの名前（フォルダ名）だけ。候補はどれもファイル名が
                          SKILL.md 固定なので、フルパスは出さない（#1466）。 */}
                      <span className="flex min-w-0 items-center gap-1.5 text-sm font-medium text-foreground">
                        <Folder className="size-3.5 shrink-0 text-muted-foreground" />
                        <span className="truncate">{c.name}</span>
                      </span>
                    </button>

                    {/* 中身プレビュー（Dialog）。ここから編集・保存もできる（#1466）。 */}
                    <>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={uiT("{{value0}} の SKILL.md を表示", { value0: c.name })}
                        className="shrink-0 text-muted-foreground hover:text-foreground"
                        onClick={() => { if (projectDir) setPreview({ projectDir, path: c.path }) }}
                      >
                        <Eye className="size-4" />
                      </Button>
                      {preview?.path === c.path && preview.projectDir === projectDir && (
                        <MarkdownPreviewDialog projectDir={projectDir} relPath={c.path} open
                          onOpenChange={(next) => { if (!next) setPreview(null) }} source="routine-picker" />
                      )}
                    </>
                  </div>
                )
              })}
            </div>
            {current && (
              <Button onClick={() => onRun(current.path)} className="gap-1.5">
                <Play className="size-4" />
                {uiT("この指示書で実行")}</Button>
            )}
          </div>
        )}

      </div>
    </div>
  )
}
