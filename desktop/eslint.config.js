import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  // src-tauri/target は Rust ビルド成果物（tauri-codegen が生成する埋め込み JS 資産等）で
  // 手書きコードではないため対象外にする（#949）。src-tauri/binaries は同梱する doggies core
  // （PyInstaller の onedir ツリー。playwright driver の JS を含む）で、これも手書きではない。
  // ビルド / provision 済みの環境でしか実在しないため、無視しないと `npm run lint` が
  // 「環境によって落ちる」状態になる（#1919 で発見）。
  { ignores: ['dist', 'src-tauri/target', 'src-tauri/gen', 'src-tauri/binaries'] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ['**/*.{ts,tsx}'],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      'react-refresh/only-export-components': [
        'warn',
        { allowConstantExport: true },
      ],
      '@typescript-eslint/no-explicit-any': 'off',
    },
  },
  // shadcn/ui の vendored ファイル（components/ui + 同梱の use-mobile hook）は原本そのまま使う方針。
  // eslint-plugin-react-hooks v7 の新ルールに生成コードが抵触するため、当該ファイル群に限り無効化する。
  {
    files: ['src/components/ui/**', 'src/hooks/use-mobile.ts'],
    rules: {
      'react-refresh/only-export-components': 'off',
      'react-hooks/purity': 'off',
      'react-hooks/set-state-in-effect': 'off',
    },
  },
)
