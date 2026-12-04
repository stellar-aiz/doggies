import { uiMessage } from "@/lib/ui-message"
// 同梱の第三者ライセンス告知（`THIRD_PARTY_NOTICES.md`）の取得と保存（#2096・表示専用）。
//
// 取得は sbom.ts と同じ「1 イベントで resolve する Promise アダプタ」で
// `doggies deps notices --json` を叩く。告知は 1 セッション中変わらない（配布物に同梱された
// 静的ファイル）のでメモ化し、タブを開き直すたびにサブプロセスを再起動しない。
//
// **本文は加工しない。** 配布物に入っている Markdown をそのまま表示する。画面側で整形し直すと
// 「画面に出ているもの」と「配布物に入っているもの」が別物になり、告知の器として意味を失う。
// Markdown レンダラも入れない（憲章 3: 依存を増やさない。等幅でそのまま読めれば足りる）。

import { invoke } from '@tauri-apps/api/core'
import { chooseSavePath } from './dialog'
import type { DoggiesNoticesRead } from './doggies'
import { spawnDoggies } from './doggies'

export type { DoggiesNoticesRead } from './doggies'

function fetchNotices(repoRoot: string): Promise<DoggiesNoticesRead> {
  return new Promise((resolve, reject) => {
    const fail = (error: unknown) => reject(error instanceof Error ? error : new Error(String(error)))
    spawnDoggies({
      secretCapabilities: [],
      repoRoot,
      args: ['deps', 'notices', '--json'],
      onEvent: (envelope) => {
        if (envelope.event === 'notices_read') resolve(envelope.payload)
        else if (envelope.event === 'error') fail(new Error(envelope.payload.message))
      },
      onClose: () => reject(new Error('doggies deps notices closed without emitting a result')),
      onError: fail,
    }).catch(fail)
  })
}

let cachedNotices: Promise<DoggiesNoticesRead> | null = null

/** 同梱の告知を読み出す（メモ化）。失敗時はキャッシュを残さず再試行可能にする。 */
export function getNotices(repoRoot: string): Promise<DoggiesNoticesRead> {
  if (!cachedNotices) {
    cachedNotices = fetchNotices(repoRoot).catch((e: unknown) => {
      cachedNotices = null
      throw e
    })
  }
  return cachedNotices
}

/** 保存ダイアログの既定ファイル名。version 入りで、複数保存しても取り違えない。 */
export function defaultNoticesName(version: string | null): string {
  return `${['THIRD_PARTY_NOTICES', version].filter(Boolean).join('-')}.md`
}

/**
 * 告知を利用者が選んだ場所へ保存する。保存したパスを返し、キャンセル時は null。
 *
 * SBOM の書き出し（#2094）と同じ理由で Rust 側が**同梱ファイルの実体コピー**として書く。
 * 情シスへ渡るのは配布物に載っているものとバイト単位で同じである。
 */
export async function exportNotices(sourcePath: string, defaultName: string): Promise<string | null> {
  const destPath = await chooseSavePath(defaultName, {
    title: uiMessage("第三者ライセンス告知の保存先を選択"),
    filter: { name: 'Markdown', extensions: ['md'] },
  })
  if (!destPath) return null
  await invoke('export_notices', { srcPath: sourcePath, destPath })
  return destPath
}

/** テスト専用: メモ化キャッシュをリセットする。 */
export const __testing = {
  resetNoticesCache: () => {
    cachedNotices = null
  },
}
