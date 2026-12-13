import { useState } from "react"

/**
 * 入力中の文字列の置き場（#166）。打鍵のたびに画面全体（長い会話履歴を含む）を描き直さないよう、
 * 文字列は画面の state に置かず、購読した入力欄だけが再描画される。画面は送信・会話切替・復元の
 * 時点でだけ読み書きする。
 */
export interface ComposerDraft {
  get(): string
  set(text: string): void
  subscribe(listener: () => void): () => void
}

function createComposerDraft(): ComposerDraft {
  let text = ""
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

/** 画面の寿命と同じだけ生きる下書きを 1 つ作る。 */
export function useComposerDraft(): ComposerDraft {
  return useState(createComposerDraft)[0]
}
