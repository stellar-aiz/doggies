/** Compile-time identity, independent of projects, user settings and debug assertions. */
export const isDevelopmentBuild = import.meta.env.DOGGIES_BUILD_CHANNEL === "development"

export function settingsWindowTitle(label: string) {
  return isDevelopmentBuild ? `${label} — doggies (DEV)` : label
}
