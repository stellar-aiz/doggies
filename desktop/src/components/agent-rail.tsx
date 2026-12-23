import { useState } from "react"
import { AlertTriangle, ChevronDown, ChevronRight, X } from "lucide-react"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { cn } from "@/lib/utils"
import { detailLabel, dogName, dogProject, primaryLabel } from "@/components/agent-run-label"
import { RunningDot } from "@/components/running-dot"
import { TREE_GUIDE_CLASS } from "@/components/tree-guide"
import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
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
//
// Issue #153 で行をプロジェクト（projectPath）ごとの見出しの下にまとめ、見出しごとに開閉できる
// ようにした。閉じても見出しに実行中 / 終了の件数が残るので、複数案件を並行しても「どこに
// 何が残っているか」を開かずに読める。同名の別フォルダは projectPath で分ける。開閉状態は
// 画面内だけに持ち、保存しない（既定は開く。自動整備だけは閉じる、Issue #500）。
//
// Issue #171 で配下の行を一段字下げした（pl-3 + 行内 gap-1.5）。主表示・補足は text-xs（12px）
// から 11px に下げ、ペイン最小幅 160px でも省略前に読める文字数が字下げ前を下回らない。
//
// Issue #197 で状態の印を行頭から行末の 1 か所に寄せた。行末は稼働中なら点滅する点、終了なら「×」で、
// 右端を縦に見るだけで作業中の行と片付けられる行を見分けられる。行頭の点と行末の「×」の 2 か所に
// 分かれていると、点が動くのを待つか反対側を見ないと状態が読めなかった。
//
// Issue #456 で配下の行に右ペインのツリーと同じ縦線を引き、見出しの下のどこまでが同じグループかを
// 線でたどれるようにした。あわせて稼働中の主表示を青にし、作業名を読む位置でも稼働中が分かる。
// 終了すると既定の文字色に戻る。行末の印と読み上げは従来どおり残す。

/** 時刻を "HH:MM" で。経過秒のライブ更新はしない（タイマーを持たない）。 */
const clock = (at: number) => (at > 0 ? new Date(at).toTimeString().slice(0, 5) : null)

/** 開始 / 終了時刻の静的表記。稼働中 "HH:MM 開始"・終了 "HH:MM〜HH:MM"。不明（0）は出さない。 */
function timeLabel(run: AgentRun): string | null {
  const started = clock(run.startedAt)
  const finished = run.status !== "running" ? clock(run.finishedAt ?? 0) : null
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

/** 見出しの開閉と識別に使うキー。案件は projectPath（絶対パス）、自動整備はパスになりえない固定値。 */
const AUTO_TIDY_KEY = "auto-tidy"

type ProjectGroup = { key: string; title: string; runs: AgentRun[]; running: number; finished: number; startedAt: number }

/**
 * runs を projectPath ごとにまとめる。自動整備だけは案件をまたいで 1 つの見出しにまとめる（Issue #369）。
 * 案件を往来するたびに走るので、案件ごとに出すと依頼した作業が埋もれる。行の補助行が案件名を出すので、
 * まとめても対象は分かる。グループ内は provider の並び順を保つ。グループは最も早い
 * 開始時刻の順（同時刻は初出順）。provider の並びは終了行を末尾へ送るので、初出順だと作業が
 * 終わるたびに見出しの位置が入れ替わり、閉じたまま件数を追えなくなる。ただし自動整備は
 * 開始時刻によらず最後に置く（Issue #421）。依頼した作業より関心が低く、先に始まっても上に出さない。
 */
function groupByProject(runs: AgentRun[]): ProjectGroup[] {
  const groups = new Map<string, ProjectGroup>()
  for (const run of runs) {
    const key = run.automatic ? AUTO_TIDY_KEY : run.projectPath
    let group = groups.get(key)
    if (!group) {
      const title = run.automatic ? uiT("自動整備") : run.projectName
      group = { key, title, runs: [], running: 0, finished: 0, startedAt: run.startedAt }
      groups.set(key, group)
    }
    group.runs.push(run)
    group.startedAt = Math.min(group.startedAt, run.startedAt)
    if (run.status !== "running") group.finished += 1
    else group.running += 1
  }
  const last = (group: ProjectGroup) => (group.key === AUTO_TIDY_KEY ? 1 : 0)
  return [...groups.values()].sort((a, b) => last(a) - last(b) || a.startedAt - b.startedAt)
}

/**
 * 行末の状態の枠。稼働中の点と終了の「×」が同じ幅・位置に入れ替わるので、状態が変わっても作業名の
 * 開始位置と表示幅は動かない（Issue #197）。
 */
const STATUS_SLOT = "mt-1.5 flex size-5 shrink-0 items-center justify-center"

function RunRow({ run, onSelect, onDismiss }: { run: AgentRun; onSelect: (run: AgentRun) => void; onDismiss: (id: string) => void }) {
  const tooltip = tooltipOf(run)
  const finished = run.status !== "running"
  const primary = primaryLabel(run)
  const secondary = secondaryLabel(run)
  return (
    // 消すボタンは行のボタンの横に並べる（#171）。重ねて置くと、ボタンの幅に合わせて文字側の余白を
    // 手で揃える必要があり、揃え損ねると作業名と重なる。
    <SidebarMenuItem className="flex items-start">
      <SidebarMenuButton
        size="sm"
        className="h-auto min-w-0 flex-1 items-start gap-1.5"
        onClick={() => onSelect(run)}
        tooltip={tooltip || undefined}
        title={tooltip || undefined}
      >
        {/* 状態の読み上げは行に残す（Issue #197）。見える印は行末だけにあり、行の外の点は読み上げない。 */}
        <span className="sr-only">
          {finished ? uiT("{{value0}} 終了", { value0: dogName(run) }) : uiT("{{value0}} 稼働中", { value0: dogName(run) })}
        </span>
        <span className="min-w-0 flex-1 text-[11px] leading-4">
          <span className={cn("block truncate", !finished && "text-sky-700 dark:text-sky-300")}>{primary}</span>
          {run.status === "failed" && (
            <span className="flex items-center gap-1 text-destructive">
              <AlertTriangle className="size-3" aria-hidden="true" />
              {uiT("失敗しました")}
            </span>
          )}
          {secondary && <span className="block truncate text-muted-foreground">{secondary}</span>}
        </span>
      </SidebarMenuButton>
      {/* 消すボタンは状態表示ではなく操作（確認済みにして一覧から消す）。button は行の
          sibling なので、押しても行の遷移は発火しない。hover 表示にすると消す手段自体が
          見つからないため常時出す。印は通知を閉じるのと同じ ×（#171）: 言語を問わず通じ、
          文言の長さで作業名の幅を奪わない。✓ は成功と読めるので使わない（成否不明の終了もある）。意味は title（ツールチップ）と aria-label が言葉で補う。
          稼働中は同じ枠に点滅する点だけを置き、押せるものを置かない（停止と誤解させない）。 */}
      {finished ? (
        <button
          type="button"
          className={cn(STATUS_SLOT, "rounded-md text-sidebar-foreground outline-hidden ring-sidebar-ring hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2")}
          onClick={() => onDismiss(run.id)}
          aria-label={uiT("{{value0}} を確認済みにして一覧から消す", { value0: primary })}
          title={uiT("確認済みにして一覧から消す")}
        >
          <X className="size-3.5" aria-hidden="true" />
        </button>
      ) : (
        <span className={STATUS_SLOT} aria-hidden="true">
          <RunningDot />
        </span>
      )}
    </SidebarMenuItem>
  )
}

export function AgentRail({ onSelect }: { onSelect: (run: AgentRun) => void }) {
  useUiTranslation()
  const { runs, dismiss } = useAgentRuns()
  // 閉じた見出しのキー（案件は projectPath、自動整備は AUTO_TIDY_KEY）。案件の既定は開く（初めて現れた案件の作業を見落とさない）。
  // 自動整備は利用者が普段見ないので、閉じて始める（Issue #500）。
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set([AUTO_TIDY_KEY]))
  const toggle = (key: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev)
      if (!next.delete(key)) next.add(key)
      return next
    })

  return (
    // プロジェクト一覧（可変長）を押し潰さないよう、高さは固定せず上限 + スクロールにする。
    <SidebarGroup className="shrink-0 border-t border-sidebar-border">
      <SidebarGroupLabel>{uiT("作業")}{runs.length > 0 ? ` (${runs.length})` : ""}</SidebarGroupLabel>
      <SidebarGroupContent className="max-h-56 overflow-y-auto">
        {runs.length === 0 ? (
          <p className="px-2 py-1.5 text-xs text-muted-foreground">{uiT("稼働中のエージェントはありません")}</p>
        ) : (
          groupByProject(runs).map((group) => {
            const open = !collapsed.has(group.key)
            const counts = uiT("実行中 {{running}}・終了 {{finished}}", { running: group.running, finished: group.finished })
            return (
              <section key={group.key} data-group-key={group.key}>
                {/* 見出しの読み上げ名は「案件名 + 件数」。開閉は aria-expanded が伝える。 */}
                <SidebarMenu>
                  <SidebarMenuItem>
                    <SidebarMenuButton size="sm" onClick={() => toggle(group.key)} aria-expanded={open} title={group.key === AUTO_TIDY_KEY ? group.title : group.key}>
                      {open ? <ChevronDown /> : <ChevronRight />}
                      <span className="min-w-0 flex-1 truncate font-medium">{group.title}</span>
                      <span className="shrink-0 text-xs text-muted-foreground">{counts}</span>
                    </SidebarMenuButton>
                  </SidebarMenuItem>
                </SidebarMenu>
                {/* 配下の行は右ペインのツリーと同じ縦線で所属を見せる（#171 → #456）。ml + 線 + pl の合計を旧 pl-3 の 12px に揃え、ペイン最小幅で読める文字数を減らさない。 */}
                {open && (
                  <SidebarMenu className={cn("ml-[6px] pl-[5px]", TREE_GUIDE_CLASS)}>
                    {group.runs.map((run) => <RunRow key={run.id} run={run} onSelect={onSelect} onDismiss={dismiss} />)}
                  </SidebarMenu>
                )}
              </section>
            )
          })
        )}
      </SidebarGroupContent>
    </SidebarGroup>
  )
}
