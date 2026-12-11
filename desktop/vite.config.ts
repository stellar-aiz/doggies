import path from 'path'
import { loadEnv } from 'vite'
// test セクションの型を通すため defineConfig は vitest/config から取る（vite の再 export）。
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig(({ command, mode }) => {
  // One explicit input for Vite and Rust; production dev-* builds set this in CI.
  const channel = process.env.DOGGIES_BUILD_CHANNEL ?? (command === 'serve' ? 'development' : 'stable')
  if (channel !== 'development' && channel !== 'stable') {
    throw new Error('DOGGIES_BUILD_CHANNEL must be development or stable')
  }
  // 配布の形（fat はインストーラに依存を固めた Stellar AIz の配布物）。SBOM と同じ env で申告する。
  const buildKind = process.env.DOGGIES_BUILD_KIND ?? 'slim'
  if (buildKind !== 'fat' && buildKind !== 'slim') {
    throw new Error('DOGGIES_BUILD_KIND must be fat or slim')
  }
  return {
    define: {
      'import.meta.env.DOGGIES_BUILD_CHANNEL': JSON.stringify(channel),
      'import.meta.env.DOGGIES_BUILD_KIND': JSON.stringify(buildKind),
      // Resolve at dev-server startup, not against the native app's launch cwd.
      // Production uses its bundled core and must not embed the developer's path.
      ...(command === 'serve' ? {
        'import.meta.env.VITE_DOGGIES_REPO_ROOT': JSON.stringify(path.resolve(
          __dirname,
          process.env.VITE_DOGGIES_REPO_ROOT
            ?? loadEnv(mode, __dirname, 'VITE_DOGGIES_REPO_ROOT').VITE_DOGGIES_REPO_ROOT
            ?? '..',
        )),
      } : {}),
    },
    plugins: [react(), tailwindcss()],
    // TauriがbeforeDevCommand / beforeBuildCommandへ渡すtarget platformだけをfrontendへ公開する。
    // TAURI_全体を許可するとsigning secretまでbundleし得るため、公式推奨のTAURI_ENV_に限定する。
    envPrefix: ['VITE_', 'TAURI_ENV_'],
    server: {
      watch: {
        // Cargo生成物のlocked DLLをViteが監視しないよう、targetだけを除外する。
        ignored: ['**/src-tauri/target/**'],
      },
      // Same port as devUrl in tauri.conf.json5. Fail when taken instead of drifting to a
      // port the app never loads (#2728); worktrees override both via --port --strictPort.
      port: 5173,
      strictPort: true,
    },
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src'),
      },
    },
    test: {
      // jsdom に無い DOM API のダミーを全テスト共通で置く（詳細は src/test-setup.ts）。
      setupFiles: ['./src/test-setup.ts'],
    },
  }
})
