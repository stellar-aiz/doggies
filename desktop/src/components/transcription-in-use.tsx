// 会議後の文字起こしに、この PC でいま使われる手段を表示する（#3172）。追加と選択は高度な設定にまとめる。
// どの手段を使うかは Core の文字起こしの手段の表が決め、ここは `settings get --json whisper.model` の `in_use` を読むだけ。
// 会議ごとに変わるものではないので、シェパードの開始画面ではなくアプリの設定画面に置く（#3159）。
import { SpeechModels } from "./speech-models"
import { useCallback, useEffect, useState } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { uiMessage } from "@/lib/ui-message"
import { useInstallFromPack } from "@/hooks/useInstallFromPack"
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
  const reload = useCallback(() => {
    let cancelled = false
    getTranscriptionInUse(REPO_ROOT)
      .then((found) => { if (!cancelled) setInUse(found) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [])
  useEffect(reload, [reload])

  const pack = useInstallFromPack(reload)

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
        {/* モデルが揃っていても出す。配り直したパックを入れ直すと plugin が新しい版に替わる（#59）。
            モデルを選ばせる場所ではない（モデルが揃っていれば写さない）。 */}
        <div className="mt-3 space-y-2">
          <p className="text-xs text-muted-foreground">
            {uiT("回線が細いときは、配られたフォルダ（models フォルダを含むもの）から音声認識モデルを入れられます。フォルダに plugins フォルダがあれば plugin も入り、新しいフォルダで入れ直すと新しい版に替わります。")}</p>
          <Button type="button" variant="outline" size="sm" disabled={pack.phase === "running"}
            onClick={() => void pack.install()}>
            {uiT("ファイルから入れる")}</Button>
          {pack.phase === "running" && (
            <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              {uiT("音声認識モデルをファイルから入れています…")}</p>
          )}
          {/* モデルを実際に写したときだけ（揃っていた・plugin だけの入れ直しでは出さない。#59）。plugin が断られて
              run が失敗でも、写したモデルは入っているので出す。 */}
          {pack.phase !== "running" && pack.modelsInstalled && (
            <p role="status" className="text-sm text-muted-foreground">{uiT("音声認識モデルを入れました。")}</p>
          )}
          {pack.phase !== "running" && pack.plugins.length > 0 && (
            <ul aria-label={uiT("入れた plugin")} className="text-sm text-muted-foreground">
              {pack.plugins.map((plugin) => (
                <li key={plugin.name}>
                  {renderUiMessage(uiMessage("plugin {{name}} {{version}} を入れました。",
                    { name: plugin.name, version: plugin.version ?? "-" }))}</li>
              ))}
            </ul>
          )}
          {pack.phase === "failed" && (
            <p role="alert" className="text-sm text-destructive">
              {renderUiMessage(uiMessage("ファイルから入れられませんでした: {{value0}}", { value0: pack.failure }))}</p>
          )}
        </div>
        <SpeechModels reload={reload} />
      </CardContent>
    </Card>
  )
}
