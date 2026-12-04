// パス操作の薄いラッパー。`@tauri-apps/*` の import を lib に閉じる層責務
// （CLAUDE.md「desktop（Tauri アプリ）」）のための境界で、components からはこの関数を呼ぶ。

import { join } from '@tauri-apps/api/path'

/** パス片を OS の区切り文字で連結する（Windows なら `\`、macOS/Linux なら `/`）。
 * 新規プロジェクトの「作成先の親フォルダ + 新規フォルダ名」を 1 本のパスにするために使う
 * （#1863）。区切り文字を frontend で自前に決め打つと Windows で壊れるため、必ず
 * ネイティブ側の実装（`@tauri-apps/api/path` の `join`）に委ねる。 */
export function joinPath(...parts: string[]): Promise<string> {
  return join(...parts)
}
