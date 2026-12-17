import { useCallback, useEffect, useRef, useState } from "react"

/** ホームに戻ったら先頭の操作を表示する。会話の末尾追従は登録しない。 */
function showHomeStart(viewport: HTMLDivElement | null) {
  if (viewport) viewport.scrollTop = 0
}

/** 送信時の着地点。表示時は全サーフェスで末尾を見せる（#2878）。 */
export type ChatSurfaceAnchor = "turn-start" | "bottom"
const NEAR_BOTTOM_PX = 96

/**
 * スクロールの単一契約: 送信は発言を上端、表示は末尾。
 * 初回・会話切替・再表示をここで検知し、末尾を読んでいる間だけ内容全体の伸びに追従する。
 * ペインが宣言するのは beginTurn() だけ。bottom の既存利用者は内容更新の宣言にも使える。
 */
export function useChatSurface({ anchor, conversationKey }: { anchor: ChatSurfaceAnchor; conversationKey?: string }) {
  const anchorRef = useRef<HTMLDivElement | null>(null)
  const turnRef = useRef<HTMLDivElement | null>(null)
  const scrollElementRef = useRef<HTMLDivElement | null>(null)
  const followRef = useRef(true)
  const lastScrollTopRef = useRef(0)
  const pendingSendRef = useRef(false)
  const [turnNonce, setTurnNonce] = useState(0)
  const [reservation, setReservation] = useState<{ key?: string; height: number } | null>(null)
  // 会話を離れた時点で送信用の空白を捨てる。戻っても古い予約を復活させない。
  if (reservation && reservation.key !== conversationKey) setReservation(null)
  const detachScrollRef = useRef<(() => void) | null>(null)
  const followFrameRef = useRef(0)

  const followBottom = useCallback(() => {
    cancelAnimationFrame(followFrameRef.current)
    followFrameRef.current = requestAnimationFrame(() => {
      const el = scrollElementRef.current
      if (!el || el.clientHeight === 0 || !followRef.current || pendingSendRef.current) return
      // 送信用の予約内に収まる返答では上端配置を保つ。領域の伸縮も再配置の理由にしない。
      const turn = turnRef.current
      const reserved = parseFloat(turn?.style.minHeight ?? "0") || 0
      if (turn && reserved > 0 && turn.scrollHeight <= reserved + 1) return
      el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight)
      lastScrollTopRef.current = el.scrollTop
    })
  }, [])

  const scrollRef = useCallback((el: HTMLDivElement | null) => {
    detachScrollRef.current?.()
    detachScrollRef.current = null
    scrollElementRef.current = el
    if (!el) return
    let height = 0
    const onScroll = () => {
      // display:none が起こす scroll イベントは読み戻しではない。
      if (!el.clientHeight || pendingSendRef.current) return
      const upward = el.scrollTop < lastScrollTopRef.current - 1
      const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX
      if (upward) followRef.current = false
      else if (nearBottom) followRef.current = true
      lastScrollTopRef.current = el.scrollTop
    }
    const measureChatViewport = () => {
      const nextHeight = el.clientHeight
      if (nextHeight > 0 && height === 0) {
        // 再表示は新しい訪問。送信用の空白を外して実際の会話末尾を見せる。
        pendingSendRef.current = false
        followRef.current = true
        setReservation(null)
      } else if (height > 0 && nextHeight > 0 && height !== nextHeight) {
        const delta = nextHeight - height
        setReservation(current => current && ({ ...current, height: Math.max(0, current.height + delta) }))
      }
      height = nextHeight
      followBottom()
    }
    // 最新ターン以外の履歴・カード・画像の伸びも拾う。スクロール DOM 自体は高さ固定。
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measureChatViewport)
    const observeContent = () => {
      observer?.disconnect()
      observer?.observe(el)
      for (const child of el.children) observer?.observe(child)
      followBottom()
    }
    const mutations = new MutationObserver(observeContent)
    mutations.observe(el, { childList: true, subtree: true, characterData: true })
    el.addEventListener("scroll", onScroll, { passive: true })
    observeContent()
    measureChatViewport()
    detachScrollRef.current = () => {
      el.removeEventListener("scroll", onScroll)
      observer?.disconnect()
      mutations.disconnect()
      cancelAnimationFrame(followFrameRef.current)
    }
  }, [followBottom])

  const beginTurn = useCallback(() => {
    if (anchor === "turn-start") {
      pendingSendRef.current = true
      followRef.current = true
      setReservation({ key: conversationKey, height: Math.max(0, (scrollElementRef.current?.clientHeight ?? 0) - 32) })
    }
    setTurnNonce(n => n + 1)
  }, [anchor, conversationKey])

  useEffect(() => {
    pendingSendRef.current = false
    followRef.current = true
    followBottom()
    return () => cancelAnimationFrame(followFrameRef.current)
  }, [conversationKey, followBottom])

  useEffect(() => {
    if (!turnNonce) return
    if (anchor === "bottom") {
      followBottom()
      return
    }
    let settleFrame = 0
    const frame = requestAnimationFrame(() => {
      const target = anchorRef.current
      const scroll = scrollElementRef.current
      if (!pendingSendRef.current || !target || !scroll || !scroll.clientHeight) return
      const align = () => {
        if (!pendingSendRef.current) return
        target.scrollIntoView({ behavior: "auto", block: "start" })
        lastScrollTopRef.current = scroll.scrollTop
        pendingSendRef.current = false
      }
      // #2828: 短いターンでも scroll margin を含めて上端に届く高さを実測で確保する。
      const margin = parseFloat(getComputedStyle(target).scrollMarginTop) || 0
      const padding = parseFloat(getComputedStyle(scroll).scrollPaddingTop) || 0
      const targetTop = target.getBoundingClientRect().top - scroll.getBoundingClientRect().top
        + scroll.scrollTop - scroll.clientTop - margin - padding
      const missing = targetTop - (scroll.scrollHeight - scroll.clientHeight)
      if (missing > 0) {
        setReservation(current => current && ({ ...current,
          height: Math.max(current.height, turnRef.current?.getBoundingClientRect().height ?? 0) + Math.ceil(missing) + 1,
        }))
        settleFrame = requestAnimationFrame(align)
      } else align()
    })
    return () => { cancelAnimationFrame(frame); cancelAnimationFrame(settleFrame) }
  }, [turnNonce, anchor, conversationKey, followBottom])

  return { scrollRef, homeRef: showHomeStart, anchorRef, turnRef,
    turnMinHeight: reservation?.key === conversationKey ? reservation?.height : undefined,
    beginTurn }
}
