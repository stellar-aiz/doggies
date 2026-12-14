import { useCallback, useEffect, useLayoutEffect, useRef } from "react"
import type { WorkspaceAgentKind } from "@/components/ai-agent/agents"
import { recordAppDiagnostic } from "@/lib/app-log"

type Measuring = { from: WorkspaceAgentKind; to: WorkspaceAgentKind; start: number; frame?: number }

/**
 * 犬のタブ切替えの所要時間を applog の `agent_tab` に 1 行残す（Issue #213）。
 *
 * 区間はタブ操作の受付から、切替え先を画面に反映した後の最初の `requestAnimationFrame`
 * コールバック（最初の描画の直前）まで。描き終わった時刻を保証する値ではなく、表示に
 * かかった時間の近似値。裏で動く CLI の完了は待たない。
 *
 * `shown` は実際に表示している犬（選択値が表示対象外なら別の犬になる）。初回表示・再表示・
 * 同じタブの再選択・タブ操作以外の変更は記録しない。計測中に別の選択で上書きされた、
 * 画面が非表示になった、破棄されたときはその計測を捨てる。計測や記録の失敗で切替えを止めない。
 *
 * 返す関数がタブの `onValueChange`。計測を始めてから `select` で表示を切り替える。
 */
export function useAgentTabTiming(
  shown: WorkspaceAgentKind, select: (next: WorkspaceAgentKind) => void,
): (next: WorkspaceAgentKind) => void {
  const measuring = useRef<Measuring | null>(null)

  const discard = useCallback(() => {
    const frame = measuring.current?.frame
    if (frame !== undefined) cancelAnimationFrame(frame)
    measuring.current = null
  }, [])

  const onTab = useCallback((next: WorkspaceAgentKind) => {
    try {
      discard()
      if (next !== shown) measuring.current = { from: shown, to: next, start: performance.now() }
    } catch { /* 計測の失敗で切替えを止めない */ }
    select(next)
  }, [shown, select, discard])

  // 切替え先が DOM に反映された直後（描画前）に、次の描画直前のコールバックを予約する。
  // 表示が切替え先と違うなら、タブ操作の結果ではない変化に重なったので捨てる。
  useLayoutEffect(() => {
    const current = measuring.current
    if (!current) return
    if (current.to !== shown) { discard(); return }
    if (current.frame !== undefined) return
    try {
      current.frame = requestAnimationFrame(() => {
        measuring.current = null
        if (document.visibilityState === "hidden") return
        try {
          recordAppDiagnostic({
            event: "agent_tab", from: current.from, to: current.to,
            duration_ms: Math.round(performance.now() - current.start),
          })
        } catch { /* 記録の失敗で次の切替えを止めない */ }
      })
    } catch {
      measuring.current = null
    }
  }, [shown, discard])

  // 非表示の間は描画が止まり、戻ったときの値が表示時間を表さないので捨てる。破棄時も捨てる。
  useEffect(() => {
    const onVisibility = () => { if (document.visibilityState === "hidden") discard() }
    document.addEventListener("visibilitychange", onVisibility)
    return () => {
      document.removeEventListener("visibilitychange", onVisibility)
      discard()
    }
  }, [discard])

  return onTab
}
