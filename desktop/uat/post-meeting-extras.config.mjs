// 会議後に作るもの（#2544）の専用検証エントリ。production config から参照しない。
// 実 ShepherdPane と実 provider を描画し、外部 I/O だけを置き換える:
// - 会議（listen）/ 議事録の作り直し / 取り込みは、議事録の処理の wire を fixture で流す（LLM 0 turn）
// - 会議後に作るもの（post-meeting-extras --list / 実行）は、dev server が**本物の doggies CLI**を
//   子プロセスで起動して JSONL をそのまま返す（図解は実 LLM。合成した会議データの project でだけ使う）
//
// 起動: EXTRAS_UAT_PROJECT=<合成 project> EXTRAS_UAT_LOG=<applog の写し> npm run dev --
//   --config uat/post-meeting-extras.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/post-meeting-extras.html?scenario=meeting|meeting-fail|regenerate|import|diagram-fail
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const project = process.env.EXTRAS_UAT_PROJECT
const appLog = process.env.EXTRAS_UAT_LOG
const repoRoot = path.resolve('..')
if (!project || !appLog) throw new Error('EXTRAS_UAT_PROJECT と EXTRAS_UAT_LOG を指定してください')

const minutesDir = path.join(project, '1_Communication', 'Minutes')
const minutesName = fs.readdirSync(minutesDir).find((name) => name.endsWith('.md'))
const sessionTs = fs.readdirSync(path.join(project, '.doggies', 'sessions'))[0]

const bridge = `
const PROJECT=${JSON.stringify(project)};
const MINUTES_PATH=${JSON.stringify(path.join(minutesDir, minutesName))};
const SESSION_TS=${JSON.stringify(sessionTs)};
const params=new URLSearchParams(location.search);
const scenario=params.get('scenario')||'meeting';
const minutesDelay=Number(params.get('minutesDelay')||'6000');
export const DEFAULT_SHEPHERD_LANGUAGE='ja';
window.extrasUat={logs:[],spawned:[]};
const env=(event,payload,level='info')=>({event,ts:new Date().toISOString(),level,stage:null,payload});
// 議事録の処理（fixture）。post_meeting_started のあと minutesDelay ms で議事録ができる（または失敗する）。
function minutesFlow(options){
  options.onEvent(env('post_meeting_started',{steps:['minutes'],session_ts:SESSION_TS}));
  setTimeout(()=>{
    if(scenario==='meeting-fail') options.onEvent(env('post_meeting_failed',{error:'confined プロセスでの議事録生成が失敗しました（exit 1）'},'error'));
    else options.onEvent(env('minutes_written',{minutes_path:MINUTES_PATH,text:'背景: 社内勉強会の日程を決めた。'}));
    setTimeout(()=>options.onClose({code:scenario==='meeting-fail'?1:0,signal:null}),300);
  },minutesDelay);
}
export function runShepherdListen(options){
  setTimeout(()=>{options.onEvent(env('listen_started',{project_name:'UAT',session_ts:SESSION_TS,interval:30}));
    options.onEvent(env('audio_capture_started',{source:'mic'}));
    options.onEvent(env('transcript_appended',{source:'onsite',text:'では勉強会の日程を決めましょう。'}));},200);
  return {stop(){minutesFlow(options)},kill(){options.onClose({code:null,signal:9})}};
}
export function runRegenerateMinutes(options){setTimeout(()=>minutesFlow(options),300);return {cancel(){}}}
export function runIngest(options){setTimeout(()=>minutesFlow(options),300);return {cancel(){}}}
export function runChatMinutes(){return {cancel(){}}}
export async function listRecordings(){
  return scenario==='regenerate'?[{sessionTs:SESSION_TS,transcriptBytes:120,preview:'[onsite] では勉強会の日程を決めましょう。',audioFile:null,minutesRel:null}]:[];
}
export function runShepherdLead(){return {promise:new Promise(()=>{}),cancel(){}}}
// 会議後に作るもの: 本物の CLI（dev server の /__uat/doggies が起動する）。
async function doggies(args,{onEvent,onClose,onError}){
  window.extrasUat.spawned.push(args);
  try{
    const res=await fetch('/__uat/doggies',{method:'POST',body:JSON.stringify({args,scenario})});
    const reader=res.body.getReader(); const dec=new TextDecoder(); let buf='';
    for(;;){const {done,value}=await reader.read(); if(done)break; buf+=dec.decode(value,{stream:true});
      let i; while((i=buf.indexOf('\\n'))>=0){const line=buf.slice(0,i); buf=buf.slice(i+1);
        if(line.startsWith('{"__exit"')){onClose?.({code:JSON.parse(line).__exit,signal:null});return}
        try{const e=JSON.parse(line); if(e&&e.event) onEvent?.(e)}catch{}}}
    onClose?.({code:null,signal:null});
  }catch(e){onError?.(e)}
}
export function listPostMeetingExtras(){
  return new Promise((resolve,reject)=>{doggies(['shepherd','post-meeting-extras','--list','--json'],{
    onEvent:(e)=>{if(e.event==='post_meeting_extras_listed')resolve(e.payload.steps.map((s)=>({name:s.name,label:s.label,defaultChecked:s.default})))},
    onClose:()=>reject(new Error('no list')),onError:reject})});
}
export function runPostMeetingExtras(options){
  doggies(['shepherd','post-meeting-extras','--json','--session-ts',options.sessionTs,'--minutes',options.minutesRel,
    ...options.steps.flatMap((s)=>['--step',s]),'--',options.projectDir],options);
  return {cancel(){}};
}
export async function appendAppLog(line){window.extrasUat.logs.push(line); await fetch('/__uat/applog',{method:'POST',body:line})}
export async function getAppLogDir(){return '/tmp/extras-uat'}
export function recordAppDiagnostic(fields){void appendAppLog('desktop_lifecycle '+JSON.stringify(fields))}
export function installRendererDiagnostics(){return ()=>{}}
export function useActiveProject(){return {name:'会議後に作るもの UAT',path:PROJECT}}
export function useSelectedPaths(){return {paths:scenario==='import'?['1_Communication/録音.txt']:[],toggle(){},clear(){},openTree(){}}}
export function useSetupState(){return {states:{shepherd:{phase:'completed',assets:{}},husky:{phase:'completed',assets:{}}},consentGiven:true,giveConsent(){}}}
export function useRegisterAgentRuns(){}
export async function listMinutes(){return []}
export async function readProjectFile(){return ''}
export async function writeProjectFile(){}
export function runShepherdCorrect(){return {promise:new Promise(()=>{}),cancel(){}}}
export async function invoke(){return null}
export async function getLiveTranscription(){return false}
export async function setLiveTranscription(){}
export async function getLlmBackend(){return 'claude'}
export async function setLlmBackend(){}
export async function listen(){return ()=>{}}
`

const modules = new Set([
  '@/lib/shepherd', '@/lib/app-log', '@/components/layout', '@/hooks/useSetupState', '@/hooks/useAgentRuns',
  '@/lib/project-files', '@/lib/chat', '@/lib/user-settings', '@tauri-apps/api/core', '@tauri-apps/api/event',
])

function doggiesMiddleware() {
  return {
    name: 'post-meeting-extras-cli',
    configureServer(server) {
      server.middlewares.use('/__uat/applog', (req, res) => {
        let body = ''
        req.on('data', (c) => (body += c))
        req.on('end', () => {
          fs.appendFileSync(appLog, `${new Date().toISOString()} ${body}\n`)
          res.end('ok')
        })
      })
      server.middlewares.use('/__uat/doggies', (req, res) => {
        let body = ''
        req.on('data', (c) => (body += c))
        req.on('end', () => {
          const { args, scenario } = JSON.parse(body)
          if (args[0] !== 'shepherd' || args[1] !== 'post-meeting-extras') {
            res.statusCode = 400
            return res.end()
          }
          const env = { ...process.env }
          // 図解の失敗（AC-7）: LLM CLI の認証が見えない HOME で起動し、図解の子を確実に失敗させる（課金なし）。
          if (scenario === 'diagram-fail') {
            env.HOME = '/tmp/extras-uat/empty-home'
            fs.mkdirSync(env.HOME, { recursive: true })
          }
          const child = spawn(path.join(repoRoot, '.venv', 'bin', 'doggies'), args, { cwd: repoRoot, env })
          res.setHeader('content-type', 'application/x-ndjson')
          child.stdout.on('data', (chunk) => res.write(chunk))
          child.stderr.on('data', (chunk) => fs.appendFileSync(appLog, `[stderr] ${chunk}`))
          child.on('close', (code) => res.end(`${JSON.stringify({ __exit: code })}\n`))
        })
      })
    },
  }
}

export default defineConfig({
  plugins: [
    {
      name: 'post-meeting-extras-fixture',
      enforce: 'pre',
      resolveId(id) {
        const alias = id.replace(path.resolve('src') + '/', '@/').replace(/\.(tsx?|jsx?)$/, '')
        if (modules.has(id) || modules.has(alias)) return '\0post-meeting-extras-bridge'
      },
      load(id) {
        if (id === '\0post-meeting-extras-bridge') return bridge
      },
    },
    doggiesMiddleware(),
    react(),
    tailwindcss(),
  ],
  resolve: { alias: { '@': path.resolve('src') } },
  server: { host: '127.0.0.1', strictPort: true },
})
