import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { detailLabel, dogName, dogProject, primaryLabel } from "@/components/agent-run-label"
import { FinishedDot, RunningDot } from "@/components/running-dot"
import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar"
import { useAgentRuns, type AgentRun } from "@/hooks/useAgentRuns"

// 左ペイン下部の「作業」セクション（#1395 → #1926）。稼働中 / 終了（未確認）の作業を
// 「何の作業か」（detail = 会話の題名、#1963）を主表示に一覧し、行クリックで
// 該当プロジェクトの該当の犬へ遷移する。
//
// 表示名の規則は agent-run-label.ts（OS 通知と共有、#2605）にあり、犬を増やしても
// このコンポーネントは編集しない。稼働の判定も provider 側にあり、ここには犬ごとの分岐が
// 一切無い。
//
// #1400 で「終了（未確認）」の行も出るようになった。「結果を見る」（行クリック = 遷移）と
// 「片付ける」（行末の「終了」ボタン = dismiss）は別の操作に分ける（#1634）。同一クリックに
// 束ねると、結果を見た時点で行が消えて往復できない。

/** 時刻を "HH:MM" で。経過秒のライブ更新はしない（タイマーを持たない）。 */
const clock = (at: number) => (at > 0 ? new Date(at).toTimeString().slice(0, 5) : null)

/** 開始 / 終了時刻の静的表記。稼働中 "HH:MM 開始"・終了 "HH:MM〜HH:MM"。不明（0）は出さない。 */
function timeLabel(run: AgentRun): string | null {
  const started = clock(run.startedAt)
  const finished = run.status === "finished" ? clock(run.finishedAt ?? 0) : null
  if (started && finished) return `${started}〜${finished}`
  if (started) return uiT("{{value0}} 開始", { value0: started })
  if (finished) return `〜${finished}`
  return null
}

/**
 * 補助行。detail があるときはプロジェクト名・犬名・時刻、フォールバック時（主表示が犬名・
 * プロジェクト名を含む）は時刻だけを出し、同じ情報を二度表示しない。出すものが無ければ null。
 */
// eslint-disable-next-line react-refresh/only-export-components
export function secondaryLabel(run: AgentRun): string | null {
  const time = timeLabel(run)
  if (detailLabel(run) == null) return time
  return [run.projectName, dogName(run), time].filter(Boolean).join(" · ")
}

/** ツールチップ: truncate の救済として detail 全文・プロジェクト名・犬名・時刻をすべて含める。 */
function tooltipOf(run: AgentRun): string {
  return [detailLabel(run), dogProject(run), timeLabel(run)].filter(Boolean).join(" / ")
}

export function AgentRail({ onSelect }: { onSelect: (run: AgentRun) => void }) {
  useUiTranslation()
  const { runs, dismiss } = useAgentRuns()

  return (
    // プロジェクト一覧（可変長）を押し潰さないよう、高さは固定せず上限 + スクロールにする。
    <SidebarGroup className="shrink-0 border-t border-sidebar-border">
      <SidebarGroupLabel>{uiT("作業")}{runs.length > 0 ? ` (${runs.length})` : ""}</SidebarGroupLabel>
      <SidebarGroupContent className="max-h-56 overflow-y-auto">
        {runs.length === 0 ? (
          <p className="px-2 py-1.5 text-xs text-muted-foreground">{uiT("稼働中のエージェントはありません")}</p>
        ) : (
          <SidebarMenu>
            {runs.map((run) => {
              const tooltip = tooltipOf(run)
              const finished = run.status === "finished"
              const primary = primaryLabel(run)
              const secondary = secondaryLabel(run)
              return (
                <SidebarMenuItem key={run.id}>
                  <SidebarMenuButton
                    size="sm"
                    className="h-auto items-start"
                    onClick={() => onSelect(run)}
                    tooltip={tooltip || undefined}
                    title={tooltip || undefined}
                  >
                    {finished ? (
                      <FinishedDot className="mt-1" label={uiT("{{value0}} 終了", { value0: dogName(run) })} />
                    ) : (
                      <RunningDot className="mt-1" label={uiT("{{value0}} 稼働中", { value0: dogName(run) })} />
                    )}
                    <span className={finished ? "min-w-0 flex-1 pr-8" : "min-w-0 flex-1"}>
                      <span className="block truncate">{primary}</span>
                      {secondary && <span className="block truncate text-muted-foreground">{secondary}</span>}
                    </span>
                  </SidebarMenuButton>
                  {/* 「終了」は状態表示ではなく操作（確認済みにして一覧から消す）。button は行の
                      sibling（absolute 配置）なので、押しても行の遷移は発火しない。hover 表示に
                      すると消す手段自体が見つからないため常時出す。文言は「終了」で通す:
                      成功 / 失敗の区別を持っていないので「完了」と断定しない。 */}
                  {finished && (
                    <SidebarMenuAction
                      className="aspect-auto w-auto px-1 text-xs font-medium"
                      onClick={() => dismiss(run.id)}
                      aria-label={uiT("{{value0}} を確認済みにして一覧から消す", { value0: primary })}
                      title={uiT("確認済みにして一覧から消す")}
                    >
                      {uiT("終了")}</SidebarMenuAction>
                  )}
                </SidebarMenuItem>
              )
            })}
          </SidebarMenu>
        )}
      </SidebarGroupContent>
    </SidebarGroup>
  )
}
