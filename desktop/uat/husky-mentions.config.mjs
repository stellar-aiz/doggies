// Husky のメンションの画面（#177 第 3 段）の専用検証エントリ。production config から参照しない。
// 実部品（husky-mentions.tsx・会話リスト・タブ）を、架空のメンションで描画する（CLI・LLM・チャットは起動しない）。
//
// 起動: npm run dev -- --config uat/husky-mentions.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/husky-mentions.html?scenario=home|stopped|blocked|retrying|none|draft|rejected|answering|sending|sent|unconfirmed|failed&lang=ja|en&theme=light|dark
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { '@': path.resolve('src') } },
  server: { host: '127.0.0.1', strictPort: true },
})
