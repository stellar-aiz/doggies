// dev 実行（`uv run --project`）専用。配布ビルドでは spawnDoggies/getCoreVersion が
// sidecar 経路に切り替わり本値を参照しない（#953）ため、呼び出し元（projects-provider.tsx/
// setup-provider.tsx）は無改修のまま dev/prod 両対応になる。
export const REPO_ROOT = import.meta.env.VITE_DOGGIES_REPO_ROOT ?? "../.."
