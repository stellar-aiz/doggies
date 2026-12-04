import { useTranslation } from "react-i18next"
import { i18n, translate } from "@/lib/i18n"

/** Subscribe at the rendering boundary; stored keys and execution strings stay stable. */
export function useUiTranslation() {
  useTranslation(undefined, { i18n })
  return { t: translate }
}
