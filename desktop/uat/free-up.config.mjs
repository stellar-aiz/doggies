// 「容量を減らす」ダイアログ（Issue #350）の専用検証エントリ。production config から参照しない。
// 実ダイアログと案件設定（?settings）を描画し、
// doggies の起動（lib/doggies.ts の spawnDoggies）だけを dev server 経由の実 CLI に差し替える。CLI は worktree の .venv の
// doggies を、VITE_DOGGIES_FIXTURE_HOME の HOME で起動する（利用者の ~/.doggies/config には触れない）。
//
// 1 つの種類だけ調査が遅い・失敗する状態は fixture では作れないので、調査（--only-stdin なし）の応答だけを ?scan= で
// 組み替える（#3607 と同じく、単位の完了順と遅延・失敗を制御する模擬通信）。削除（--only-stdin）は実 CLI のまま。
//   ?scan=real          実 CLI の応答をそのまま渡す
//   ?scan=hold-<unit>   その単位の途中経過と最後の結果を渡さない（その種類は「調査中」のまま）
//   ?scan=fail-<unit>   その単位を調べられなかったことにする（最後の結果の failed_units に足し、その規則の候補を除く）
//   ?scan=fail-all      全単位を調べられなかったことにする
//
// 起動: VITE_DOGGIES_FIXTURE_HOME=<fixtures.desktop_home> \
//         npm run dev -- --config uat/free-up.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/free-up.html?lang=ja|en&scan=...&project=<fixture free_up の案件の絶対パス>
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
const windows = process.platform === 'win32'
const doggies = path.resolve('..', '.venv', ...(windows ? ['Scripts', 'doggies.exe'] : ['bin', 'doggies']))
// vite の module id は Windows でも `/` 区切り
const doggiesModule = path.resolve('src/lib/doggies.ts').replaceAll('\\', '/')
// 別のページから dev server へ POST されても doggies を起動させない（CSRF）。起動ごとの乱数を shim に埋め、
// ヘッダーで照合する。Origin はこの dev server 自身だけ、起動できるのはダイアログが実際に呼ぶ verb だけ。
const token = randomBytes(32).toString('hex')
const projects = JSON.parse(fs.readFileSync(path.join(home, 'free-up.json'), 'utf8'))
const settingsProjects = new Set([projects.project, projects.empty_project])
function allowedCommand(args) {
  const verb = args.slice(0, 2).join(' ')
  if (['doberman groom', 'connector list', 'plugin list'].includes(verb)) return true
  if (verb !== 'project settings') return false
  const [project, key] = args.slice(args.indexOf('--') + 1)
  if (!settingsProjects.has(project)) return false
  if (['list', 'get'].includes(args[2])) return true
  return args[2] === 'set' && args[3] === '--json' && args[4] === '--' && args.length === 8 &&
    (key === 'doberman.auto_delete_recordings' || key === 'project.type') && args[5] === project
}
// 子に渡す env は doggies（uv の venv）の起動に要るものだけ。HOME は fixture に差し替える。
const CHILD_ENV_KEYS = ['PATH', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TMPDIR', 'SHELL', 'USER', 'LOGNAME', 'TZ', 'SYSTEMROOT', 'PATHEXT', 'COMSPEC']
// Windows の一時領域と端末内の領域（会議のロックの置き場）も fixture HOME の中へ向ける（TEMP は free-up.json の conversation_temp）。
const localEnv = windows
  ? { TEMP: path.join(home, 'free-up-temp'), TMP: path.join(home, 'free-up-temp'),
      LOCALAPPDATA: path.join(home, 'AppData', 'Local'), APPDATA: path.join(home, 'AppData', 'Roaming') }
  : {}

// spawnDoggies を、dev server の /__uat/doggies へ argv と stdin を渡す実装に置き換える。調査の応答は ?scan= で組み替える。
const shim = `
export const UAT_TOKEN = ${JSON.stringify(token)}
function reshape(lines, mode) {
  if (mode === 'real') return { lines, hold: false }
  const scanned = lines.filter((l) => l.event === 'groom_scanned')
  const final = lines.find((l) => l.event === 'groom_planned')
  const units = scanned.map((l) => l.payload.unit)
  const target = mode === 'fail-all' ? units : [mode.replace(/^(hold|fail)-/, '')]
  const kept = scanned.filter((l) => !target.includes(l.payload.unit))
  if (mode.startsWith('hold-')) return { lines: kept, hold: true }
  const failedRules = scanned.filter((l) => target.includes(l.payload.unit)).flatMap((l) => l.payload.rules)
  const failed = scanned.filter((l) => target.includes(l.payload.unit))
    .map((l) => ({ unit: l.payload.unit, rules: l.payload.rules, reason: 'RuntimeError' }))
  const candidates = final.payload.candidates.filter((c) => !failedRules.includes(c.rule))
  const payload = { ...final.payload, candidates, failed_units: failed,
    total_bytes: candidates.reduce((sum, c) => sum + c.size_bytes, 0) }
  return { lines: [...kept, { ...final, level: 'error', payload }], hold: false }
}
export async function spawnDoggies(options) {
  const response = await fetch('/__uat/doggies', {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-uat-token': ${JSON.stringify(token)} },
    body: JSON.stringify({ args: options.args, stdinLine: options.stdinLine }),
  })
  if (!response.ok) throw new Error('uat doggies bridge: ' + response.status)
  const { stdout, code } = await response.json()
  let lines = []
  for (const line of stdout.split('\\n')) {
    if (!line.trim()) continue
    try { lines.push(JSON.parse(line)) } catch { options.onUnparseableLine?.(line) }
  }
  const scanning = options.args[1] === 'groom' && !options.args.includes('--only-stdin')
  const mode = new URLSearchParams(location.search).get('scan') ?? 'real'
  const shaped = scanning ? reshape(lines, mode) : { lines, hold: false }
  // 単位ごとに少し間を空けて渡す（届いた順に画面が変わることを見せる）。
  for (const line of shaped.lines) {
    if (scanning) await new Promise((resolve) => setTimeout(resolve, 300))
    options.onEvent(line)
  }
  if (!shaped.hold) options.onClose?.({ code: scanning && mode !== 'real' ? 1 : code, signal: null })
  return { kill: async () => {}, terminate: async () => {} }
}
`

export default defineConfig({
  plugins: [
    {
      name: 'free-up-real-cli',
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
        // どちらの口も、この dev server 自身のページからの JSON の POST で、起動ごとの乱数を持つものだけを通す。
        const allowed = (req, res) => {
          const address = server.httpServer?.address()
          const self = address && typeof address === 'object' ? [`http://127.0.0.1:${address.port}`, `http://localhost:${address.port}`] : []
          const given = Buffer.from(String(req.headers['x-uat-token'] ?? ''))
          const status = req.method !== 'POST' ? 405
            : !self.includes(req.headers.origin ?? '') ? 403
              : !(req.headers['content-type'] ?? '').startsWith('application/json') ? 415
                : given.length !== token.length || !timingSafeEqual(given, Buffer.from(token)) ? 403 : 0
          if (status) reject(res, status)
          return !status
        }
        server.middlewares.use('/__uat/doggies', (req, res) => {
          if (!allowed(req, res)) return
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
            if (!allowedCommand(args)) {
              process.stderr.write(`[uat] rejected verb: ${args.slice(0, 2).join(' ')}\n`)
              return reject(res, 403)
            }
            const env = Object.fromEntries(CHILD_ENV_KEYS.filter((k) => process.env[k] !== undefined).map((k) => [k, process.env[k]]))
            const child = spawn(doggies, args, { env: { ...env, ...localEnv, HOME: home, USERPROFILE: home } })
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
