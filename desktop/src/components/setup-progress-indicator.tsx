import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useState } from "react"
import { Loader2, AlertTriangle, CheckCircle2, ChevronRight, Circle, Copy, FolderOpen, X } from "lucide-react"
import { useSetupState } from "@/hooks/useSetupState"
import { assetLabel, combineSetupStates, installedPlugins, serializeSetupDiagnostics, type AssetState, type AssetStatus } from "@/lib/setup"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { getAppLogDir } from "@/lib/app-log"
import { openInFileManager } from "@/lib/reveal"
import { Notice } from "@/components/ai-agent/notice"
import { renderUiMessage } from "@/lib/i18n"
import { uiMessage } from "@/lib/ui-message"

// state.assets（Record）を表示順の配列へ変換する（#999）。Object.entries は挿入順を
// 保持するため、asset_queued イベントの到着順（= setup.py _build_assets() の定義順）が
// そのまま表示順になる。DOM を伴わない純粋関数としてテスト可能にするため export する。
// eslint-disable-next-line react-refresh/only-export-components
export function toAssetRows(assets: Record<string, AssetState>): { asset: string; status: AssetStatus; error?: string }[] {
  return Object.entries(assets).map(([asset, { status, error }]) => ({ asset, status, error }))
}

function AssetStatusIcon({ status }: { status: AssetStatus }) {
  switch (status) {
    case "completed":
      return <CheckCircle2 className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-500" />
    case "failed":
      return <AlertTriangle className="size-3.5 shrink-0 text-destructive" />
    case "downloading":
      return <Loader2 className="size-3.5 shrink-0 animate-spin" />
    case "queued":
      return <Circle className="size-3.5 shrink-0 text-muted-foreground/50" />
  }
}

// 非モーダルの常設進捗表示（#952 AC-1/AC-2）。セットアップ完了後は何も表示しない。
// #999: 完了数カウントだけでなくアセット単位の内訳を表示し、どれが処理中かを可視化する。
export function SetupProgressIndicator() {
  useUiTranslation()
  const { states, consentGiven } = useSetupState()
  const [copyStatus, setCopyStatus] = useState<"idle" | "copied" | "failed">("idle")
  const [pluginsDismissed, setPluginsDismissed] = useState(false)
  // 全実行を 1 つの箱に畳んで見せるのはここだけ（能力ゲートには使わない。#1573）。
  const state = combineSetupStates(Object.values(states))
  // 閉じたのはその run の結果だけ。新しい run が始まったら（完了でなくなったら）戻し、次の完了で出す（#59）。
  if (pluginsDismissed && state.phase !== "completed") setPluginsDismissed(false)

  if (!consentGiven) return null
  if (state.phase === "completed") {
    // 依存パックから plugin を入れたときだけ、完了後も名前と版を残す（#59）。閉じるまで出す。
    const plugins = installedPlugins(state.assets)
    if (plugins.length === 0 || pluginsDismissed) return null
    return (
      <div role="status" className="fixed right-4 bottom-4 z-40 w-64 rounded-md border border-border bg-background px-3 py-2 text-xs shadow-lg">
        <div className="flex items-center gap-2 font-medium text-muted-foreground">
          <CheckCircle2 className="size-4 shrink-0 text-emerald-600 dark:text-emerald-500" />
          <span className="flex-1">{uiT("ファイルから入れました")}</span>
          <button type="button" aria-label={uiT("閉じる")} onClick={() => setPluginsDismissed(true)}
            className="rounded-sm outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring">
            <X className="size-4" />
          </button>
        </div>
        <ul aria-label={uiT("入れた plugin")} className="mt-1.5 space-y-1 text-muted-foreground">
          {plugins.map((plugin) => (
            <li key={plugin.name}>
              {renderUiMessage(uiMessage("plugin {{name}} {{version}} を入れました。",
                { name: plugin.name, version: plugin.version ?? "-" }))}</li>
          ))}
        </ul>
      </div>
    )
  }

  const isFailed = state.phase === "failed"
  const rows = toAssetRows(state.assets)
  const diagnosticsText = serializeSetupDiagnostics(states)

  const copyDiagnostics = async () => {
    try {
      await navigator.clipboard.writeText(diagnosticsText)
      setCopyStatus("copied")
    } catch {
      setCopyStatus("failed")
    }
  }

  return (
    <div className="fixed right-4 bottom-4 z-40 w-64 rounded-md border border-border bg-background px-3 py-2 text-xs shadow-lg">
      {isFailed ? (
        <Dialog onOpenChange={(open) => { if (!open) setCopyStatus("idle") }}>
          <DialogTrigger asChild>
            <button
              type="button"
              className="group flex w-full items-center gap-2 rounded-sm text-left font-medium text-destructive outline-none transition-colors hover:bg-destructive/10 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
            >
              <AlertTriangle className="size-4 shrink-0" />
              <span className="flex-1">{uiT("AI のセットアップに失敗しました")}</span>
              <ChevronRight
                aria-hidden="true"
                className="size-4 shrink-0 transition-transform group-data-[state=open]:rotate-90"
              />
            </button>
          </DialogTrigger>
          <DialogContent className="grid-rows-[auto_minmax(0,1fr)] overflow-y-hidden sm:max-w-2xl">
            <div
              data-testid="setup-diagnostics-layout"
              className="grid min-h-0 grid-rows-[auto_auto_minmax(0,1fr)_auto] gap-4 overflow-hidden"
            >
              <DialogHeader>
                <DialogTitle>{uiT("AIセットアップの診断情報")}</DialogTitle>
                <DialogDescription>
                  {uiT("セットアップ実行ごとの状態と、取得できた失敗理由です。")}</DialogDescription>
              </DialogHeader>
              <Notice>
                {uiT("ローカルパスなどが含まれる場合があります。外部へ共有する前に内容を確認してください。 APIキーなどの設定値は診断対象に含めていません。")}
              </Notice>
              <pre
                aria-label={uiT("AIセットアップ診断情報")}
                tabIndex={0}
                className="min-h-0 select-text overflow-auto whitespace-pre-wrap break-all rounded-md border bg-muted/40 p-3 text-xs"
              >
                {diagnosticsText}
              </pre>
              <div className="flex flex-col gap-2">
                <span aria-live="polite" className="sr-only">
                  {copyStatus === "copied" ? uiT("診断情報をコピーしました。") : ""}
                </span>
                {copyStatus === "failed" && (
                  <p aria-live="polite" className="text-xs text-muted-foreground">
                    {uiT("コピーできませんでした。上の本文を選択して手動でコピーしてください。")}</p>
                )}
                <DialogFooter>
                  <Button variant="outline" onClick={() => void getAppLogDir().then(openInFileManager)}>
                    <FolderOpen />
                    {uiT("アプリログを開く")}</Button>
                  <Button onClick={() => void copyDiagnostics()}>
                    {copyStatus === "copied" ? <CheckCircle2 /> : <Copy />}
                    {copyStatus === "copied" ? uiT("コピーしました") : uiT("診断情報をコピー")}
                  </Button>
                </DialogFooter>
              </div>
            </div>
          </DialogContent>
        </Dialog>
      ) : (
        <div className="flex items-center gap-2 font-medium text-muted-foreground">
          <Loader2 className="size-4 shrink-0 animate-spin" />
          <span>{uiT("AI を準備中…")}</span>
        </div>
      )}
      {rows.length > 0 && (
        <ul className="mt-1.5 space-y-1">
          {rows.map(({ asset, status, error }) =>
            status === "failed" && error ? (
              <Tooltip key={asset}>
                <TooltipTrigger asChild>
                  <li className="flex cursor-default items-center gap-2 text-muted-foreground">
                    <AssetStatusIcon status={status} />
                    <span className="truncate underline decoration-dotted">{assetLabel(asset)}</span>
                  </li>
                </TooltipTrigger>
                <TooltipContent side="left" className="max-w-64 text-wrap">
                  {error}
                </TooltipContent>
              </Tooltip>
            ) : (
              <li key={asset} className="flex items-center gap-2 text-muted-foreground">
                <AssetStatusIcon status={status} />
                <span className="truncate">{assetLabel(asset)}</span>
              </li>
            )
          )}
        </ul>
      )}
    </div>
  )
}
