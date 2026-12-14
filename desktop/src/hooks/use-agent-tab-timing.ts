import { useCallback, useEffect, useLayoutEffect, useRef } from "react"
import type { WorkspaceAgentKind } from "@/components/ai-agent/agents"
import { recordAppDiagnostic } from "@/lib/app-log"

type Pending = { from: WorkspaceAgentKind; to: WorkspaceAgentKind; start: number }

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
 * 返す関数はタブの `onValueChange` で、表示を切り替える前に呼ぶ。
 */
export function useAgentTabTiming(shown: WorkspaceAgentKind): (next: WorkspaceAgentKind) => void {
  const pending = useRef<Pending | null>(null)
  const frame = useRef<number | null>(null)

  const discard = useCallback(() => {
    pending.current = null
    if (frame.current !== null) {
      try { cancelAnimationFrame(frame.current) } catch { /* 計測の失敗で切替えを止めない */ }
      frame.current = null
    }
  }, [])

  const begin = useCallback((next: WorkspaceAgentKind) => {
    try {
      discard()
      if (next === shown) return
      pending.current = { from: shown, to: next, start: performance.now() }
    } catch {
      pending.current = null
    }
  }, [shown, discard])

  // 切替え先が DOM に反映された直後（描画前）に、次の描画直前のコールバックを予約する。
  useLayoutEffect(() => {
    const measuring = pending.current
    if (!measuring || frame.current !== null) {
      // 予約後に表示が変わったら、タブ操作の結果ではない変化に重なったので捨てる。
      if (measuring && measuring.to !== shown) discard()
      return
    }
    if (measuring.to !== shown) { discard(); return }
    try {
      frame.current = requestAnimationFrame(() => {
        frame.current = null
        const done = pending.current
        pending.current = null
        if (done !== measuring || document.visibilityState === "hidden") return
        try {
          recordAppDiagnostic({
            event: "agent_tab", from: done.from, to: done.to,
            duration_ms: Math.round(performance.now() - done.start),
          })
        } catch { /* 記録の失敗で次の切替えを止めない */ }
      })
    } catch {
      discard()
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

  return begin
}
