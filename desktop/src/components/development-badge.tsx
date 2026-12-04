import { useUiTranslation } from "@/hooks/useUiTranslation"
import { isDevelopmentBuild } from "@/lib/build-channel"

/** Static identity: no click target, dismissal, status announcement or runtime lookup. */
export function DevelopmentBadge() {
  const { t } = useUiTranslation()
  if (!isDevelopmentBuild) return null
  return <span className="development-badge" data-testid="development-badge">{t("開発版")}</span>
}
