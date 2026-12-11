/** Compile-time identity, independent of projects, user settings and debug assertions. */
export const isDevelopmentBuild = import.meta.env.DOGGIES_BUILD_CHANNEL === "development"

/**
 * fat（本体と依存を 1 つのインストーラに固めた、配布者が顧客ごとに配る配布物）か。
 * fat だけが、起動時に利用の許諾（activation key file）を求め、同梱の依存パックから依存を入れる。
 */
export const isFatBuild = import.meta.env.DOGGIES_BUILD_KIND === "fat"

export function settingsWindowTitle(label: string) {
  return isDevelopmentBuild ? `${label} — doggies (DEV)` : label
}
