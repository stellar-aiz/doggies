import { createContext, useCallback, useContext, useRef, type ReactNode } from "react"

// ランチャーカードのフォーカス契約（#1925）。
//
// 最初の実装（PR #1964）は、パネル側が MutationObserver でカードの DOM を舐め、
// `data-launcher-inputs` と `aria-busy="true"` という 2 つの目印から「たぶんここが最初の入力欄」
// 「たぶんまだ読込中」を推測していた。この目印はどこにも宣言されておらず、新しいカードを作る人が
// 知りようがない。付け忘れたカードはフォーカスが変な場所へ飛ぶが、エラーにはならないので
// 誰も気づかないまま出荷される。
//
// 契約を反転する。パネルが渡すのは「あなたが今アクティブなランチャーです」の 1 ビットだけで、
// **どこへ移すか / いつ移してよいか**はカード自身が ref と ready で宣言する（候補の到着を
// 待つべきかはカード固有の事情で、カードだけが知っている）。宣言を書かなければ何も起きず、
// 画面の構造を変えてもフォーカスは壊れない。
const LauncherFocusContext = createContext(false)

/** アクティブなランチャーかどうかをカードへ配る。判定の正本は composer-policy（パネル側）。 */
export function LauncherFocusProvider({ active, children }: { active: boolean; children: ReactNode }) {
  return <LauncherFocusContext.Provider value={active}>{children}</LauncherFocusContext.Provider>
}

/**
 * 「最初の入力・選択項目」へ 1 度だけフォーカスを移す ref を返す。
 *
 * - アクティブなランチャーでなければ何もしない（応答終了で自由入力欄が戻るときに
 *   ユーザーのフォーカスを奪わないのは、その局面では active が false になるため）。
 * - ready=false の間は移さない。非同期に候補が届くカードは、届いてから true にする。
 * - 移すのは 1 度だけ。以降の再描画で入力中のフォーカスを引き戻さない。
 */
// eslint-disable-next-line react-refresh/only-export-components
export function useLauncherFocus<T extends HTMLElement>(ready = true) {
  const active = useContext(LauncherFocusContext)
  const moved = useRef(false)
  // effect ではなく ref コールバックで移す。ready が変われば ref の同一性も変わるので、
  // 候補が届いた時点（＝対象要素が実在する時点）でちょうど 1 度呼ばれる。
  return useCallback(
    (node: T | null) => {
      if (!node || !active || !ready || moved.current) return
      moved.current = true
      node.focus({ preventScroll: true })
    },
    [active, ready]
  )
}
