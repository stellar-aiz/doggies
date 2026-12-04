// 所属（org）の設定と作成・インポート画面（#3149）の専用検証エントリ。production config から参照しない。
// 実ダイアログを描画し、doggies の起動（lib/doggies.ts の spawnDoggies）だけを dev server 経由の実 CLI に
// 差し替える。CLI は worktree の .venv の doggies を、VITE_DOGGIES_FIXTURE_HOME の HOME で起動する
// （利用者の ~/.doggies/config には触れない）。Tauri の IPC（フォルダ選択・診断ログ）は entry 側の mockIPC。
//
// 起動: VITE_DOGGIES_FIXTURE_HOME=<fixtures.desktop_home.path> \
//         npm run dev -- --config uat/org-settings.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/org-settings.html?lang=ja|en&pick=<フォルダ選択で返す絶対パス>
import { spawn } from 'node:child_process'
import { randomBytes, timingSafeEqual } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const fixtureHome = process.env.VITE_DOGGIES_FIXTURE_HOME
if (!fixtureHome) throw new Error('VITE_DOGGIES_FIXTURE_HOME が必要です（利用者の HOME で CLI を起動しないため）')
const home = fs.realpathSync(fixtureHome)
const doggies = path.resolve('..', '.venv', 'bin', 'doggies')
const doggiesModule = path.resolve('src/lib/doggies.ts')
// 別のページから dev server へ POST されても doggies を起動させない（CSRF）。起動ごとの乱数を shim に埋め、
// ヘッダーで照合する。Origin はこの dev server 自身だけ、起動できるのはダイアログが実際に呼ぶ verb だけ。
const token = randomBytes(32).toString('hex')
const ALLOWED_VERBS = new Set(['project list', 'project create', 'project import', 'project settings', 'connector list', 'plugin list', 'org list'])
// 子に渡す env は doggies（uv の venv）の起動に要るものだけ。HOME は fixture に差し替える。
const CHILD_ENV_KEYS = ['PATH', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TMPDIR', 'SHELL', 'USER', 'LOGNAME', 'TZ']

// spawnDoggies を、dev server の /__uat/doggies へ argv と stdin を渡す実装に置き換える。
const shim = `
export async function spawnDoggies(options) {
  const response = await fetch('/__uat/doggies', {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-uat-token': ${JSON.stringify(token)} },
    body: JSON.stringify({ args: options.args, stdinLine: options.stdinLine }),
  })
  if (!response.ok) throw new Error('uat doggies bridge: ' + response.status)
  const { stdout, code } = await response.json()
  for (const line of stdout.split('\\n')) {
    if (!line.trim()) continue
    try { options.onEvent(JSON.parse(line)) } catch { options.onUnparseableLine?.(line) }
  }
  options.onClose?.({ code, signal: null })
  return { kill: async () => {}, terminate: async () => {} }
}
`

export default defineConfig({
  plugins: [
    {
      name: 'org-settings-real-cli',
      enforce: 'pre',
      transform(code, id) {
        if (id.split('?')[0] !== doggiesModule) return null
        return code.replace('export async function spawnDoggies(', 'async function realSpawnDoggies(') + shim
      },
      configureServer(server) {
        const reject = (res, status) => {
          res.statusCode = status
          res.end()
        }
        server.middlewares.use('/__uat/doggies', (req, res) => {
          const address = server.httpServer?.address()
          const self = address && typeof address === 'object' ? [`http://127.0.0.1:${address.port}`, `http://localhost:${address.port}`] : []
          if (req.method !== 'POST') return reject(res, 405)
          if (!self.includes(req.headers.origin ?? '')) return reject(res, 403)
          if (!(req.headers['content-type'] ?? '').startsWith('application/json')) return reject(res, 415)
          const given = Buffer.from(String(req.headers['x-uat-token'] ?? ''))
          if (given.length !== token.length || !timingSafeEqual(given, Buffer.from(token))) return reject(res, 403)
          let body = ''
          req.on('data', (chunk) => (body += chunk))
          req.on('end', () => {
            let request
            try {
              request = JSON.parse(body)
            } catch {
              return reject(res, 400)
            }
            const { args, stdinLine } = request ?? {}
            if (!Array.isArray(args) || !args.every((a) => typeof a === 'string')) return reject(res, 400)
            if (stdinLine !== undefined && (typeof stdinLine !== 'string' || stdinLine.includes('\n'))) return reject(res, 400)
            if (!ALLOWED_VERBS.has(args.slice(0, 2).join(' '))) {
              process.stderr.write(`[uat] rejected verb: ${args.slice(0, 2).join(' ')}\n`)
              return reject(res, 403)
            }
            const env = Object.fromEntries(CHILD_ENV_KEYS.filter((k) => process.env[k] !== undefined).map((k) => [k, process.env[k]]))
            const child = spawn(doggies, args, { env: { ...env, HOME: home, USERPROFILE: home } })
            let stdout = ''
            child.stdout.on('data', (chunk) => (stdout += chunk))
            child.stderr.on('data', (chunk) => process.stderr.write(`[doggies ${args.slice(0, 3).join(' ')}] ${chunk}`))
            if (stdinLine !== undefined) child.stdin.write(stdinLine + '\n')
            child.stdin.end()
            child.on('close', (code) => {
              process.stderr.write(`[uat] doggies ${args.filter((a) => !a.startsWith('/')).join(' ')} -> ${code}\n`)
              res.setHeader('content-type', 'application/json')
              res.end(JSON.stringify({ stdout, code }))
            })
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
