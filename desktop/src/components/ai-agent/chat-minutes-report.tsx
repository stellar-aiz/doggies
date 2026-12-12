import { CircleSlash, FileText } from "lucide-react"

import { Notice } from "@/components/ai-agent/notice"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import type { ChatMinutesRun } from "@/hooks/useMinutesJob"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { basename } from "@/lib/utils"

const OUTCOME_TEXT = {
  completed: "チャットの議事録の作成が終わりました。",
  nothing_new: "増えた会話はありませんでした。議事録は変えていません。",
  failed: "一部または全部が失敗しました。もう一度実行すると、失敗した所から続けます。",
  no_result: "一部または全部が失敗しました。もう一度実行すると、失敗した所から続けます。",
  stopped: "停止しました。できた議事録は残っています。もう一度実行すると、残りを作ります。",
} as const

/** チャットから議事録を作った結果（#164）。実行中は、そこまでにできた分だけを出す。 */
export function ChatMinutesReport({ run, onOpen }: { run: ChatMinutesRun; onOpen: (relPath: string) => void }) {
  useUiTranslation()
  const made = run.days.filter((day) => (day.outcome === "created" || day.outcome === "rebuilt") && day.path)
  const skipped = run.days.filter((day) => day.outcome === "skipped")
  const failedDays = run.days.filter((day) => day.outcome === "failed")
  const failed = run.end?.outcome === "failed" || run.end?.outcome === "no_result"
  return (
    <>
      {run.end && !failed && <p role="status" className="text-sm">{uiT(OUTCOME_TEXT[run.end.outcome])}</p>}
      {run.end && failed && <Notice>{run.end.error ? renderUiMessage(run.end.error) : uiT(OUTCOME_TEXT[run.end.outcome])}</Notice>}
      {run.fetches.map((fetch, i) =>
        fetch.ok ? (
          <div key={i} className="text-xs text-muted-foreground">
            {fetch.threads > 0
              ? uiT("{{name}}: {{threads}} スレッド（{{messages}} 件）を取り込みました", { name: fetch.connector, threads: fetch.threads, messages: fetch.messages })
              : uiT("{{name}}: 増えた会話はありません", { name: fetch.connector })}
            {fetch.restarted && (
              <span className="mt-1 block">{uiT("続きからではなく、初回として取り込みました。これより前の会話は抜けていることがあります。")}</span>
            )}
          </div>
        ) : (
          <Notice key={i}>
            {uiT("会話を取り込めませんでした（{{name}}）: {{reason}}", { name: fetch.connector ?? "connector", reason: fetch.message })}
          </Notice>
        )
      )}
      {run.skippedRuns > 0 && (
        <Notice>{uiT("前に取り込んだ会話のうち {{count}} 回分を読めず、飛ばしました。", { count: run.skippedRuns })}</Notice>
      )}
      {made.length > 0 && (
        <ul aria-label={uiT("できた議事録")} className="flex flex-col gap-1">
          {made.map((day) => (
            <li key={day.date}>
              <button
                type="button"
                onClick={() => onOpen(day.path!)}
                className="flex w-full items-center gap-2 rounded-md border border-border px-3 py-2 text-left text-sm hover:bg-accent/50"
              >
                <FileText className="size-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0 flex-1 truncate">{basename(day.path!)}</span>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {day.outcome === "created" ? uiT("新しく作成") : uiT("作り直し")}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {skipped.map((day) => (
        <p key={day.date} className="flex items-center gap-2 text-xs text-muted-foreground">
          <CircleSlash className="size-4 shrink-0" />
          {uiT("{{date}}: 決定も依頼も無いので、議事録は作りませんでした", { date: day.date })}
        </p>
      ))}
      {failedDays.map((day) => (
        <Notice key={day.date}>
          {uiT("{{date}}: {{message}}（{{reason}}）", {
            date: day.date, message: day.message ?? uiT("議事録を作れませんでした"), reason: day.reason ?? "unknown",
          })}
        </Notice>
      ))}
    </>
  )
}
