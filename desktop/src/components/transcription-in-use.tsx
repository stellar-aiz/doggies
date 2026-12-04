// 会議後の文字起こしに、この PC でいま使われる手段を表示する（#3172）。選択はさせない（何もしなければ既定が動く）。
// どの手段を使うかは Core の文字起こしの手段の表が決め、ここは `settings get --json whisper.model` の `in_use` を読むだけ。
// 会議ごとに変わるものではないので、シェパードの開始画面ではなくアプリの設定画面に置く（#3159）。
import { useEffect, useState } from "react"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { REPO_ROOT } from "@/lib/repoRoot"
import { getTranscriptionInUse, type TranscriptionInUse } from "@/lib/user-settings"

function languageLabel(language: string): string {
  if (language === "ja") return uiT("日本語の会議")
  if (language === "en") return uiT("英語の会議")
  return language
}

function describe(entry: TranscriptionInUse): string {
  if (entry.recognizer === null) return uiT("使える手段がありません（モデルを取得してください）")
  return entry.modelName ?? uiT("OS 内蔵の認識")
}

export function TranscriptionInUseCard() {
  useUiTranslation()
  // null = 読み込み中、または読めなかった（出さない。文字起こしは Core の決まりどおりに動く）
  const [inUse, setInUse] = useState<TranscriptionInUse[] | null>(null)

  // user 層は全 project 共通。モデルの取得や CLI からの変更も拾えるよう、表示のたびに読み直す。
  useEffect(() => {
    let cancelled = false
    getTranscriptionInUse(REPO_ROOT)
      .then((found) => { if (!cancelled) setInUse(found) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [])

  if (inUse === null) return null
  return (
    <Card className="gap-4 py-4">
      <CardHeader className="gap-1 px-4">
        <CardTitle>{uiT("文字起こしの手段")}</CardTitle>
        <CardDescription>{uiT("会議後の文字起こしに、この端末でいま使われるものです。")}</CardDescription>
      </CardHeader>
      <CardContent className="px-4">
        <dl aria-label={uiT("文字起こしの手段")} className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          {inUse.map((entry) => (
            <div key={entry.language} className="contents">
              <dt className="text-muted-foreground">{languageLabel(entry.language)}</dt>
              <dd className={entry.recognizer === null ? "text-destructive" : "font-medium"}>{describe(entry)}</dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  )
}
