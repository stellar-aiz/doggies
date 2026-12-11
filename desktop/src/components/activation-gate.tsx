import { useCallback, useEffect, useRef, useState, type ReactNode } from "react"
import { KeyRound, Loader2 } from "lucide-react"
import { ScrollViewport } from "@/components/ui/pane"
import { Button } from "@/components/ui/button"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useSetupState } from "@/hooks/useSetupState"
import { isFatBuild } from "@/lib/build-channel"
import { chooseFile } from "@/lib/dialog"
import { REPO_ROOT } from "@/lib/repoRoot"
import {
  bundledDepsPackDir,
  recordActivation,
  runActivationImport,
  runActivationStatus,
  type ActivationStatus,
} from "@/lib/activation"

// 利用の許諾（activation key file）の全画面ゲート。fat のビルドだけが描く。
//
// fat は、許諾が確かめられるまで子（プロジェクト画面）を一度も描かない。確かめるのは起動時の 1 回で、
// 通った後はこの状態を戻さない（子は実行中の犬を抱えるので、途中で差し替えない。#1395 / #1967 と同じ理由）。
// slim では何も確かめず、子をそのまま返す。
//
// 画面には、Core が照合に使う値（この PC のアカウント）をそのまま出す。利用者はそれを窓口に送り、受け取った
// ファイルをここで読み込む。事前に集めた値と 1 文字食い違って起動できない、という事故を避けるため。
export function ActivationGate({ children }: { children: ReactNode }) {
  if (!isFatBuild) return <>{children}</>
  return <FatActivationGate>{children}</FatActivationGate>
}

/** 落ちた確認の名前（Core の `services/activation.check_bytes` の `result`）を、利用者に見せる文にする。 */
function reasonText(result: string): string {
  switch (result) {
    case "unreadable": return uiT("ファイルを読めませんでした。")
    case "malformed": return uiT("許諾ファイルの形ではありません。")
    case "unsupported_format": return uiT("このアプリの版では読めない許諾ファイルです。")
    case "public_key_missing": return uiT("このアプリには許諾を確かめる鍵が入っていません。配布元に連絡してください。")
    case "bad_signature": return uiT("署名が合いません。受け取ったファイルをそのまま読み込んでください。")
    case "not_yet_effective": return uiT("まだ利用の開始日になっていません。")
    case "expired": return uiT("期限が切れています。")
    case "account_not_listed": return uiT("この PC の情報が、許諾ファイルの一覧にありません。")
    case "store_unwritable": return uiT("許諾ファイルを保存できませんでした。")
    default: return uiT("許諾を確かめられませんでした。")
  }
}

type GateState =
  | { phase: "checking" }
  | { phase: "allowed" }
  | { phase: "denied"; status: ActivationStatus | null; failure: string | null }

function FatActivationGate({ children }: { children: ReactNode }) {
  useUiTranslation()
  const [state, setState] = useState<GateState>({ phase: "checking" })
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)

  const settle = useCallback((phase: string, work: Promise<ActivationStatus>) => {
    setBusy(true)
    return work.then((status) => {
      const results = [status.imported?.result, ...status.files.map((entry) => entry.result)].filter(Boolean).join(",")
      recordActivation(phase, `allowed=${status.allowed} results=${results || "none"}`)
      setState(status.allowed ? { phase: "allowed" } : { phase: "denied", status, failure: null })
    }).catch((error: unknown) => {
      const failure = error instanceof Error ? error.message : String(error)
      recordActivation(phase, `failed: ${failure}`)
      // 前に読めたアカウントの表示は残す（確かめ直しに失敗しても、窓口へ送る値は見えるままにする）。
      setState((prev) => ({ phase: "denied", status: prev.phase === "denied" ? prev.status : null, failure }))
    }).finally(() => setBusy(false))
  }, [])

  const started = useRef(false)
  useEffect(() => {
    if (started.current) return
    started.current = true
    void settle("startup", runActivationStatus(REPO_ROOT))
  }, [settle])

  if (state.phase === "allowed") return <><BundledDepsInstall />{children}</>

  if (state.phase === "checking") {
    return (
      <ScrollViewport><div role="status" aria-live="polite" className="flex min-h-full items-center justify-center bg-background p-6">
        <div className="flex items-center gap-3 text-muted-foreground">
          <Loader2 className="size-5 animate-spin" />
          <p>{uiT("利用の許諾を確かめています…")}</p>
        </div>
      </div></ScrollViewport>
    )
  }

  const { status, failure } = state
  const account = status ? JSON.stringify(status.account, null, 2) : null
  // 読み込んだ直後はそのファイルの理由を、そうでなければ置き場にあるファイルの理由を出す。
  const reasons = status?.imported
    ? [status.imported.result]
    : [...new Set((status?.files ?? []).map((entry) => entry.result))]

  const importFile = async () => {
    const file = await chooseFile({ name: "activation key file", extensions: ["json"] })
    if (file !== null) await settle("import", runActivationImport(REPO_ROOT, file))
  }
  const copyAccount = async () => {
    if (account === null) return
    try {
      await navigator.clipboard.writeText(account)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  return (
    <ScrollViewport><div className="flex min-h-full items-center justify-center bg-background p-6" data-testid="activation-gate">
      <div className="flex w-full max-w-xl flex-col gap-5">
        <div className="flex items-center gap-3">
          <KeyRound className="size-6 text-muted-foreground" />
          <h1 className="text-xl font-semibold">{uiT("利用の許諾が必要です")}</h1>
        </div>
        <p className="text-sm text-muted-foreground">
          {uiT("このアプリを使うには、配布元が発行した許諾ファイルが必要です。下の「この PC の情報」を窓口に送り、受け取ったファイルを読み込んでください。")}</p>
        {account !== null && (
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium">{uiT("この PC の情報")}</h2>
              <Button type="button" variant="outline" size="sm" onClick={() => void copyAccount()}>
                {copied ? uiT("コピーしました") : uiT("コピー")}</Button>
            </div>
            <pre className="select-text overflow-x-auto rounded-md border bg-muted p-3 text-xs" data-testid="activation-account">{account}</pre>
          </div>
        )}
        {(reasons.length > 0 || failure !== null) && (
          <div role="alert" className="space-y-1 text-sm text-destructive">
            {reasons.map((result) => <p key={result}>{reasonText(result)}</p>)}
            {failure !== null && <p className="break-words">{uiT("許諾を確かめられませんでした。")} {failure}</p>}
          </div>
        )}
        <div className="flex gap-2">
          <Button type="button" disabled={busy} onClick={() => void importFile()}>{uiT("許諾ファイルを読み込む")}</Button>
          <Button type="button" variant="outline" disabled={busy}
            onClick={() => void settle("recheck", runActivationStatus(REPO_ROOT))}>{uiT("もう一度確かめる")}</Button>
        </div>
      </div>
    </div></ScrollViewport>
  )
}

/**
 * fat のインストーラが同梱する依存パックから、依存を入れる。許諾が通った後の最初の 1 回だけで、通信はしない。
 * 「AI のセットアップ」の同意の画面（SetupConsentDialog）は fat では出さず、ここが同意の記録も兼ねる。
 */
function BundledDepsInstall() {
  const { consentGiven, installFromPack } = useSetupState()
  const started = useRef(false)
  useEffect(() => {
    if (consentGiven || started.current) return
    started.current = true
    bundledDepsPackDir().then((pack) => {
      recordActivation("bundled-deps", "install started")
      installFromPack(pack)
    }).catch((error: unknown) => {
      recordActivation("bundled-deps", `resolve failed: ${error instanceof Error ? error.message : String(error)}`)
    })
  }, [consentGiven, installFromPack])
  return null
}
