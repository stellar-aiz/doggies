// 接続設定（Claude の接続先 URL・Claude のプロキシ。#242）の専用検証エントリ。production config から参照しない。
// 実 SettingsPage を描画する。個人設定の読み書きは、dev server の中継を通して実際の `doggies settings get/set` に
// 行わせる（検査と保存先は Core が正本）。個人設定の置き場は UAT_HOME（一時フォルダ）に向け、手元の設定に触れない。
//
// 起動: UAT_HOME=<一時フォルダ> npm run dev -- --config uat/connection-settings.config.mjs --port <port>
// 画面: /uat/connection-settings.html?lang=ja|en&theme=light|dark
import { execFile } from 'node:child_process'
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const userSettings = `
async function call(op, key, value) {
  const query = new URLSearchParams({ op, key, ...(value === undefined ? {} : { value }) })
  const envelope = await (await fetch('/__uat/settings?' + query)).json()
  if (envelope.event === 'error') throw new Error(envelope.payload.message)
  return envelope.payload
}
export async function getClaudeEndpoint(_root, key) { return (await call('get', key)).value || null }
export async function setClaudeEndpoint(_root, key, value) { await call('set', key, value) }
export async function getLlmBackend() { return 'claude' }
export async function setLlmBackend() {}
export async function setStageModel() {}
export async function getTranscriptionInUse() { throw new Error('not in this fixture') }
`

const models = `
const rows = [
  { dog: 'shepherd', stage: 'pre-meeting', model: 'sonnet', default_model: 'sonnet', source: 'frontmatter' },
  { dog: 'shepherd', stage: 'post-meeting', model: 'opus', default_model: 'opus', source: 'frontmatter' },
  { dog: 'husky', stage: 'chat', model: 'opus', default_model: 'opus', source: 'frontmatter' },
]
export async function listStageModels() { return rows }
export async function availableModels() { return ['opus', 'sonnet', 'haiku'] }
`

const bridges = {
  '@/lib/user-settings': ['\0connection-settings-user-settings', userSettings],
  '@/lib/models': ['\0connection-settings-models', models],
}

const repoRoot = path.resolve('..')
const KEYS = ['llm.claude_base_url', 'llm.claude_proxy']

export default defineConfig({
  plugins: [
    {
      name: 'connection-settings-fixture',
      enforce: 'pre',
      resolveId(id) {
        const alias = id.replace(path.resolve('src') + '/', '@/').replace(/\.(tsx?|jsx?)$/, '')
        return (bridges[id] ?? bridges[alias])?.[0]
      },
      load(id) {
        return Object.values(bridges).find(([virtual]) => virtual === id)?.[1]
      },
      configureServer(server) {
        server.middlewares.use('/__uat/settings', (req, res) => {
          const home = process.env.UAT_HOME
          const query = new URL(req.url, 'http://uat').searchParams
          const args = ['run', 'doggies', 'settings', query.get('op'), '--json', query.get('key')]
          if (query.get('op') === 'set') args.push(query.get('value') ?? '')
          res.setHeader('Content-Type', 'application/json')
          // 検証に要る 2 つの操作と 2 つのキーだけを通す。
          if (!['get', 'set'].includes(query.get('op')) || !KEYS.includes(query.get('key'))) {
            res.end(JSON.stringify({ event: 'error', payload: { message: 'not allowed in this fixture' } }))
            return
          }
          if (!home) {
            res.end(JSON.stringify({ event: 'error', payload: { message: 'UAT_HOME is not set' } }))
            return
          }
          execFile('uv', args, { cwd: repoRoot, env: { ...process.env, HOME: home, USERPROFILE: home } }, (_error, stdout) => {
            const lines = stdout.trim().split('\n').filter((line) => line.startsWith('{'))
            res.end(lines.at(-1) ?? JSON.stringify({ event: 'error', payload: { message: 'no envelope from doggies settings' } }))
          })
        })
      },
    },
    react(),
    tailwindcss(),
  ],
  resolve: { alias: { '@': path.resolve('src') } },
  server: { host: '127.0.0.1', strictPort: true },
})
