import { isFatBuild } from "@/lib/build-channel"
import { useState, useCallback, useEffect, useRef, type ReactNode } from "react"
import {
  runSetupFromPack,
  runShepherdSetup,
  applySetupEvent,
  applySetupExit,
  applySetupFailure,
  initialSetupState,
  type RunSetupOptions,
  type SetupErrorSource,
  type SetupRunKey,
  type SetupState,
} from "@/lib/setup"
import { REPO_ROOT } from "@/lib/repoRoot"
import { SetupContext } from "@/hooks/useSetupState"

// 同意の対象が広がるたびにキーを変えて取り直す（旧キーのまま広げると、既に「開始する」を押した端末が
// 新しい説明を一度も見ずに取得を走らせる。#1573 / #1826）。#2946 で対象は狭まった（資料化ツールと公式
// plugin の取得が無くなった）ので、キーは変えない。
const CONSENT_STORAGE_KEY = "doggies-setup-consent-v3"

// 同意 1 回で走らせる取得の一覧（#1573）。CLI は犬ごとに分かれているため実行もプロセス単位で分かれ、
// 状態も実行ごとに分けて配る（useSetupState の型コメント参照）。
const SETUP_RUNS: { key: SetupRunKey; start: (options: RunSetupOptions) => Promise<unknown> }[] = [
  { key: "shepherd", start: runShepherdSetup },
]

const INITIAL_STATES: Record<SetupRunKey, SetupState> = {
  shepherd: initialSetupState,
}

// セットアップ状態は Tauri Rust host 側の task registry ではなく React Context
// （renderer 側）で持つ。#949 意思決定#1（doggies.ts 冒頭コメント）の通り、Rust 側の
// 役割は capability 設定に限定され、永続化は Python runtime 側が担う。progress は
// renderer 内で完結する派生状態のため、この方針をそのまま延長する（#952）。
export function SetupProvider({ children }: { children: ReactNode }) {
  const [consentGiven, setConsentGiven] = useState(() => ["true", "pack"].includes(localStorage.getItem(CONSENT_STORAGE_KEY) ?? ""))
  const [states, setStates] = useState(INITIAL_STATES)
  // consent 済み・未消費（初回起動直後の即時起動、または前回起動の consent を
  // 引き継いだ再起動時の自動再開。#948 の冪等性により再ダウンロードは起きない）。
  const started = useRef(false)

  const startRun = useCallback((key: SetupRunKey, start: (options: RunSetupOptions) => Promise<unknown>, fromPack = false) => {
    const markFailed = (source: SetupErrorSource, error?: unknown) => {
      // 握りつぶすと診断できない（#997 で実際に原因特定に手間取った）ため、
      // devtools console に残す。UI へは allowlist 正規化した診断情報だけを渡す。
      console.error(`[doggies] ${key} setup failed:`, error)
      setStates((prev) => ({ ...prev, [key]: applySetupFailure(prev[key], source, error) }))
    }
    // spawn() 自体の失敗（バイナリ不在等）は返り値の Promise が reject する。
    // onError は spawn 成功後のプロセスライフサイクル中のエラー用で、この失敗経路は拾わない。
    start({
      repoRoot: REPO_ROOT,
      onEvent: (envelope) => {
        if (fromPack && !isFatBuild && envelope.event === "setup_completed" && !envelope.payload.failed.length) {
          localStorage.setItem(CONSENT_STORAGE_KEY, "pack")
        }
        setStates((prev) => ({ ...prev, [key]: applySetupEvent(prev[key], envelope) }))
      },
      onError: (error) => markFailed("process", error),
      onClose: (exit) => setStates((prev) => ({ ...prev, [key]: applySetupExit(prev[key], exit) })),
    }).catch((error) => markFailed("spawn", error))
  }, [])

  useEffect(() => {
    if (isFatBuild || !consentGiven || started.current || localStorage.getItem(CONSENT_STORAGE_KEY) !== "true") return
    started.current = true
    for (const { key, start } of SETUP_RUNS) startRun(key, start)
  }, [consentGiven, startRun])

  const giveConsent = useCallback(() => {
    localStorage.setItem(CONSENT_STORAGE_KEY, "true")
    setConsentGiven(true)
  }, [])

  // パック導入は通信への同意ではない。失敗・再起動後も自動取得に移らない。
  const installFromPack = useCallback((pack: string) => {
    started.current = true
    localStorage.removeItem(CONSENT_STORAGE_KEY)
    setConsentGiven(true)
    setStates((prev) => ({ ...prev, shepherd: initialSetupState }))
    startRun("shepherd", (options) => runSetupFromPack(pack, options), true)
  }, [startRun])

  return (
    <SetupContext.Provider value={{ states, consentGiven, giveConsent, installFromPack }}>{children}</SetupContext.Provider>
  )
}
