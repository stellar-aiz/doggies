/**
 * Deferred, frontend-owned copy. No React, i18next, storage or host side effects.
 * Raw strings are external/user data and are never used as translation keys.
 */
import type ja from "@/locales/ja.json"

export type UiMessageKey = keyof typeof ja
export type UiMessage = {
  key: UiMessageKey
  values?: Record<string, unknown>
  messages?: Record<string, UiMessage>
}
export type UiText = UiMessage | string
export const uiMessage = (key: UiMessageKey, values?: Record<string, unknown>): UiMessage => ({ key, values })

/** Resolution is injected by the renderer, keeping state independent of display language. */
export function resolveUiMessage(message: UiText, resolve: (key: UiMessageKey, values: Record<string, unknown>) => string): string {
  if (typeof message === "string") return message
  const values = { ...message.values }
  for (const [name, nested] of Object.entries(message.messages ?? {})) values[name] = resolveUiMessage(nested, resolve)
  return resolve(message.key, values)
}

/** Stable source-language diagnostics for Error.message and persisted legacy text, never UI translation. */
export function diagnosticUiMessage(message: UiText): string {
  return resolveUiMessage(message, (key, values) => key.replace(/\{\{(\w+)\}\}/g,
    (placeholder, name: string) => values[name] === undefined ? placeholder : String(values[name])))
}

/** External errors stay verbatim; owned errors keep their descriptor until rendering. */
export class UiError extends Error {
  readonly uiMessage: UiMessage
  constructor(key: UiMessageKey, values?: Record<string, unknown>) {
    const message = uiMessage(key, values)
    super(diagnosticUiMessage(message))
    this.name = "UiError"
    this.uiMessage = message
  }
}
export function errorUiMessage(error: unknown): UiText {
  return error instanceof UiError ? error.uiMessage : error instanceof Error ? error.message : String(error)
}
