/** Offline UI resources. Keys are the original UI copy, never user data or commands. */
import i18next from "i18next"
import { resolveUiMessage, type UiText } from "@/lib/ui-message"
import { initReactI18next } from "react-i18next"
import ja from "@/locales/ja.json"
import en from "@/locales/en.json"
import { appendAppLog } from "@/lib/app-log"

export type UiLanguage = "ja" | "en"
export const LANGUAGE_STORAGE_KEY = "doggies.ui-language"
export const LANGUAGE_EVENT = "language-changed"
export const isUiLanguage = (value: unknown): value is UiLanguage => value === "ja" || value === "en"

/** Only fixed metadata is logged; exception text can contain paths or input. */
export function logLanguage(phase: string, outcome: string, language?: UiLanguage, error?: unknown) {
  const record = `[i18n] ${JSON.stringify({ phase, outcome, language,
    window: typeof location === "undefined" ? "test" : new URLSearchParams(location.search).get("window") === "settings" ? "settings" : "main",
    exception: error instanceof Error ? error.name : error === undefined ? undefined : typeof error })}`
  try {
    void appendAppLog(record).catch(() => console.error("[i18n] app log write failed"))
  } catch {
    console.error("[i18n] app log write failed")
  }
}

export function restoredLanguage(): { language: UiLanguage; error: string | null } {
  try {
    const saved = localStorage.getItem(LANGUAGE_STORAGE_KEY)
    const language = isUiLanguage(saved) ? saved : "ja"
    logLanguage("restore", saved === null ? "default" : isUiLanguage(saved) ? "restored" : "unsupported", language)
    return { language, error: null }
  } catch (error) {
    logLanguage("restore", "failed", "ja", error)
    return { language: "ja", error: "言語を読み込めませんでした" }
  }
}

export const i18n = i18next.createInstance()
void i18n.use(initReactI18next).init({
  resources: { ja: { translation: ja }, en: { translation: en } },
  lng: "ja", supportedLngs: ["ja", "en"], fallbackLng: "ja",
  initAsync: false, keySeparator: false, nsSeparator: false,
  interpolation: { escapeValue: false }, react: { useSuspense: false },
})

export function applyLanguage(language: UiLanguage) {
  if (i18n.language !== language) void i18n.changeLanguage(language)
  if (typeof document !== "undefined") document.documentElement.lang = language
  logLanguage("apply", "succeeded", language)
}

export function translate(key: string, values?: Record<string, unknown>): string {
  if (i18n.language === "en" && Object.hasOwn(ja, key) && !i18n.exists(key, { lng: "en", fallbackLng: false })) {
    // Only dictionary keys are allowed in the log; never log an unknown input string.
    logLanguage("fallback", "missing_translation", "en")
    try { void appendAppLog(`[i18n] missing key: ${key}`).catch(() => {}) } catch { /* logged by the primary record */ }
  }
  return i18n.t(key, values ?? {}) as string
}

/** Resolve owned messages only at the rendering boundary; raw strings remain verbatim. */
export function renderUiMessage(message: UiText): string {
  return resolveUiMessage(message, translate)
}
