// OS 標準ファイラー（macOS: Finder / Windows: Explorer / Linux: 既定のファイラー）で
// フォルダを表示する薄いラッパー。`@tauri-apps/*` の import を lib に閉じる層責務
// （CLAUDE.md「desktop（Tauri アプリ）」）のための境界で、components からは
// この関数を呼ぶ（#1243）。
//
// 2 つの見せ方を使い分ける。
// - openInFileManager: 親フォルダの中で項目を選んで見せる。ファイルのパスの「Finder で表示」と
//   ログのフォルダのボタンが使う。plugin-shell の open() ではなく plugin-opener の
//   revealItemInDir() を使う（#1287）。shell の open() は scope 既定正規表現が URL 専用で
//   絶対ファイルパスを弾き、フォルダが開かなかった（#1287 回帰）。opener の
//   reveal_item_in_dir は scope 検証コードを持たない。
// - openFolderContents: フォルダの中身を開く。プロジェクトツリーのフォルダの ↗ が使う（#3184）。
//   opener の JS 側 openPath は scope の glob 次第で何も開かなくなるため使わず、プロジェクトの
//   中のフォルダだけを開く Rust のコマンド（src-tauri/src/open_folder.rs）を呼ぶ。

import { invoke } from '@tauri-apps/api/core'
import { revealItemInDir } from '@tauri-apps/plugin-opener'

/** 絶対パス（フォルダ）を OS 標準ファイラーで表示する（親フォルダ内で選択表示）。 */
export function openInFileManager(path: string): Promise<void> {
  return revealItemInDir(path)
}

/** プロジェクトの中のフォルダ（絶対パス）の中身を OS 標準ファイラーで開く。拒否・失敗は applog に残る。 */
export function openFolderContents(projectDir: string, path: string): Promise<void> {
  return invoke('open_project_folder', { projectDir, path })
}

/** 会話で示された項目を、種類に応じてファイラーに表示する。 */
export function showProjectEntry(projectDir: string, relPath: string): Promise<void> {
  return invoke('show_project_entry', { projectDir, relPath })
}
