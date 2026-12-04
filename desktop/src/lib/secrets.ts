import { uiMessage, type UiMessage } from "@/lib/ui-message"
// OS セキュアストレージ（macOS Keychain / Windows Credential Manager）へのシークレット
// 保存（#951）。実体は Rust 側 custom command（`src-tauri/src/secrets.rs`）。
//
// OS secure storage の読み出し・process cache・capability→key 対応は Rust host が所有する。
// renderer は子が必要とする capability だけを宣言し、返った値を spawn の env 構築に
// 使い切る。React state / localStorage / ファイルへは保持しない（#2181）。

import { invoke } from '@tauri-apps/api/core'

export function secretExists(key: string): Promise<boolean> {
  return invoke('secret_exists', { key })
}

export function saveSecret(key: string, value: string): Promise<void> {
  return invoke('save_secret', { key, value })
}

export function deleteSecret(key: string): Promise<void> {
  return invoke('delete_secret', { key })
}

export type SecretCapability = 'claude' | 'codex'

export function resolveSecretEnv(
  capabilities: readonly SecretCapability[],
  request: string
): Promise<Record<string, string>> {
  if (capabilities.length === 0) return Promise.resolve({})
  return invoke('resolve_secret_env', { capabilities, request })
}

// 保存前の形状検査（#2006）。ここは Tauri へ触らない純関数で、SettingsPage の保存直前に通す。
//
// 2026-09-08 の実機で壊れた値は「110 文字・2 行・82 文字目で改行」= ターミナルの折り返しを
// コピーした形だった。従来の `value.trim()` は**両端**しか削らないので、この値はそのまま
// Keychain に入り、以後すべての Claude リクエストが `Invalid auth token` で落ちた。
// 除去は貼り付け側（利用者）ではなく保存側でやる。
const OAUTH_TOKEN_PREFIX = 'sk-ant-oat01-'
export type SecretValidation = { ok: true; value: string } | { ok: false; error: UiMessage }

/**
 * 保存する値を正規化し、key ごとの形状を検査する。
 *
 * `claude_code_oauth_token` だけは (1) 空白文字を**すべて**除去し (2) `claude setup-token` が
 * 発行する prefix を要求する。他の key は従来どおり両端の空白だけを落とす（prefix の一覧を
 * 持っていないので、知らない形を弾くと正しい値まで保存できなくなる）。
 */
export function normalizeSecretValue(key: string, raw: string): SecretValidation {
  if (key !== 'claude_code_oauth_token') {
    const trimmed = raw.trim()
    return trimmed ? { ok: true, value: trimmed } : { ok: false, error: uiMessage('値を入力してください。') }
  }
  const value = raw.replace(/\s+/g, '')
  if (!value) return { ok: false, error: uiMessage('値を入力してください。') }
  if (!value.startsWith(OAUTH_TOKEN_PREFIX)) {
    return {
      ok: false,
      error: uiMessage('長命トークンの形式ではありません（{{value0}}… で始まる値）。端末で `claude setup-token` を実行し、表示された値をそのまま貼り付けてください。', { value0: OAUTH_TOKEN_PREFIX }),
    }
  }
  return { ok: true, value }
}
