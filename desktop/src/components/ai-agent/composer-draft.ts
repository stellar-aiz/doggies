import { useState } from "react"

/**
 * 入力中の文字列の置き場（#166）。打鍵のたびに画面全体（長い会話履歴を含む）を描き直さないよう、
 * 文字列は画面の state に置かず、購読した入力欄だけが再描画される。画面は送信・復元の時点でだけ
 * 読み書きする。置き場は会話ごとに 1 つで、会話が替わると入れ替わるので、別の会話へ文字を持ち越さない。
 */
export interface ComposerDraft {
  get(): string
  set(text: string): void
  subscribe(listener: () => void): () => void
}

function createComposerDraft(initialText: string): ComposerDraft {
  let text = initialText
  const listeners = new Set<() => void>()
  return {
    get: () => text,
    set: (next) => {
      if (next === text) return
      text = next
      for (const listener of listeners) listener()
    },
    subscribe: (listener) => {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
  }
}

/** 会話（target）ごとの下書きを返す。会話が替わったら、その会話の保存済みの下書きを初期値に作り直す。 */
export function useComposerDraft(target: string, initialText: string): ComposerDraft {
  const [current, setCurrent] = useState(() => ({ target, draft: createComposerDraft(initialText) }))
  if (current.target === target) return current.draft
  const next = { target, draft: createComposerDraft(initialText) }
  setCurrent(next)
  return next.draft
}
