/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly DOGGIES_BUILD_CHANNEL: "development" | "stable"
  readonly DOGGIES_BUILD_KIND: "fat" | "slim"
  // dev 用の doggies repo root 上書き（stellar:debt タグは lib/repoRoot.ts 側に集約）。
  readonly VITE_DOGGIES_REPO_ROOT?: string
  // 旧 VITE_DOGGIES_ORG_ROOT（#1155）は org_root 概念の廃止（#1215）で消費側が無くなり撤去。
  // 管理対象プロジェクトはレジストリ（~/.doggies/config/projects.json）が正典。
  // UAT / 自動テスト用の fixture HOME 注入（#1225）。設定時は spawnDoggies が doggies CLI
  // 子プロセスの env の HOME にだけ差し込み、レジストリ（Path.home() 解決）の解決先を
  // worktree ごとに隔離する（lib/doggies.ts の resolveFixtureHomeEnv 参照）。
  readonly VITE_DOGGIES_FIXTURE_HOME?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
