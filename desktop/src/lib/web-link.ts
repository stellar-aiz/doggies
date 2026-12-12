// 返答文の Web リンク（根拠の出典など）を OS の既定のブラウザで開く（#155）。
//
// WebView の `<a target="_blank">` に任せると、新しいウィンドウの扱いが WebView 次第で、
// Windows では既定のブラウザが起動しなかった。押されたら既定の遷移を止め、ここから
// plugin-opener の openUrl へ 1 回だけ渡す。`@tauri-apps/*` の import を lib に閉じる層責務
// （reveal.ts と同じ）のための境界で、components からはこの関数を呼ぶ。
//
// 渡すのは有効な絶対 http / https の URL だけ。file: や javascript:、相対・不正な URL は渡さない
// （capability の open_url もこの 2 つのスキームに限っている）。

import { openUrl } from '@tauri-apps/plugin-opener'
import { appendAppLog } from './app-log'
import { translate as uiT } from './i18n'

/** 既定のブラウザへ渡してよい URL なら、書かれたまま（クエリ・フラグメントを保ったまま）返す。 */
export function webLinkUrl(href: string | undefined | null): string | null {
  if (typeof href !== 'string') return null
  try {
    const { protocol, host } = new URL(href)
    return (protocol === 'http:' || protocol === 'https:') && host ? href : null
  } catch {
    return null
  }
}

/**
 * 既定のブラウザで開く。成功なら null、失敗なら利用者に見せる文を返す（例外は外へ出さない）。
 * 失敗は applog に `[web-link] failed` として残す。URL のパスやクエリに個人情報・トークンが
 * 入りうるので、残すのは scheme と host と理由の分類だけ（navigation_guard.rs と同じ方針）。
 */
export async function openWebLink(url: string): Promise<string | null> {
  try {
    await openUrl(url)
    return null
  } catch (error) {
    const { protocol, host } = new URL(url)
    const reason = /not allowed/i.test(String(error)) ? 'not_allowed' : 'open_failed'
    const line = `[web-link] failed scheme=${protocol.slice(0, -1)} host=${host} reason=${reason}`
    try { void appendAppLog(line).catch(() => {}) } catch { /* 記録の失敗で案内を止めない */ }
    return uiT('ブラウザで開けませんでした')
  }
}
