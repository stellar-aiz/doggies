// 会議開始カード（#2586 / #3159）の専用検証エントリ。production config から参照しない。
// 実 ShepherdPane と実 provider を描画し、外部 I/O だけを置き換える（LLM・CLI は起動しない）。
//
// 起動: npm run dev -- --config uat/shepherd-start-card.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/shepherd-start-card.html?scenario=ready|no-project|preparing|setup-failed|meeting-recording|loading|settings-error|saving&lang=ja|en&theme=light|dark
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const bridge = `
const params=new URLSearchParams(location.search);
const scenario=params.get('scenario')||'ready';
export const DEFAULT_SHEPHERD_LANGUAGE='ja';
const never=()=>new Promise(()=>{});
export function runShepherdListen({onEvent}){
  if(scenario==='meeting-recording'){
    const status=()=>onEvent({event:'audio_input_status',payload:{source:'meeting',state:'active',peak:0.5}});
    setTimeout(status,50);
    const timer=setInterval(status,1000);
    return {stop(){clearInterval(timer)},kill(){clearInterval(timer)}};
  }
  return {stop(){},kill(){}};
}
export function runRegenerateMinutes(){return {cancel(){}}}
export function runIngest(){return {cancel(){}}}
export async function listRecordings(){return []}
export function runShepherdLead(){return {promise:never(),cancel(){}}}
export function listPostMeetingExtras(){return Promise.resolve([])}
export function runPostMeetingExtras(){return {cancel(){}}}
export async function appendAppLog(){}
export async function getAppLogDir(){return '/tmp/shepherd-start-card-uat'}
export function recordAppDiagnostic(){}
export function installRendererDiagnostics(){return ()=>{}}
export function useActiveProject(){return scenario==='no-project'?null:{name:'dev_aiz_branding',path:'/tmp/shepherd-start-card-uat/dev_aiz_branding'}}
export function useSelectedPaths(){return {paths:[],toggle(){},clear(){},openTree(){}}}
const phase=scenario==='preparing'?'downloading':scenario==='setup-failed'?'failed':'completed';
export function useSetupState(){return {states:{shepherd:{phase,assets:{}},husky:{phase:'completed',assets:{}}},consentGiven:true,giveConsent(){}}}
export function useRegisterAgentRuns(){}
export async function listMinutes(){return []}
export async function findMinutesByName(){return []}
export class MinutesSearchIncompleteError extends Error {}
export async function listMinutesDir(){return {folders:[],minutes:[]}}
export async function readProjectFile(){return ''}
export async function tryWorkPlaces(path,attempt){return {path,value:await attempt(path)}}
export async function writeProjectFile(){}
export async function readProjectFileForEdit(){return {status:'missing'}}
export async function readProjectPreview(){return new ArrayBuffer(0)}
export async function resolveWorkFile(_project,path){return path}
export async function readProjectImage(){return new Blob()}
export function fileFailure(error){return {kind:'unknown',message:error instanceof Error?error.message:String(error)}}
export function runShepherdCorrect(){return {promise:never(),cancel(){}}}
export async function invoke(){return null}
export function isTauri(){return false}
export async function getLiveTranscription(){
  if(scenario==='loading')return never();
  if(scenario==='settings-error')throw new Error('~/.doggies/config/settings.json を読めません（EACCES）');
  return false;
}
export async function setLiveTranscription(){if(scenario==='saving')return never()}
export async function getDelayedTranscription(){return {minutes:0,defaultOnMinutes:8,maxMinutes:60}}
export async function setDelayedTranscription(){}
export async function getTranscriptionInUse(){return []}
export async function getLlmBackend(){return 'claude'}
export async function setLlmBackend(){}
export async function listen(){return ()=>{}}
export async function emit(){}

// チャット用の差替えはこのシナリオに閉じ、他シナリオの起動処理を維持する。
if(scenario==='chat-context'){
  runShepherdListen=({onEvent})=>{
    setTimeout(()=>{
      onEvent({event:'pre_meeting_loaded',payload:{loaded:true,root_question:'新規事業に参入すべきか'}});
      onEvent({event:'chat_available',payload:{available:true}});
      onEvent({event:'audio_input_status',payload:{source:'onsite',state:'active',peak:0.5}});
    },50);
    return {stop(){},kill(){},async chat(question){
      onEvent({event:'chat_message',payload:{text:question}});
      onEvent({event:'chat_reply',payload:{text:'質問を受け取りました。根拠を整理します。'}});
    }};
  };
}
`

const modules = new Set([
  '@/lib/shepherd', '@/lib/app-log', '@/components/layout', '@/hooks/useSetupState', '@/hooks/useAgentRuns',
  '@/lib/project-files', '@/lib/chat', '@/lib/user-settings', '@tauri-apps/api/core', '@tauri-apps/api/event',
])

export default defineConfig({
  plugins: [
    {
      name: 'shepherd-start-card-fixture',
      enforce: 'pre',
      resolveId(id) {
        const alias = id.replace(path.resolve('src') + '/', '@/').replace(/\.(tsx?|jsx?)$/, '')
        if (modules.has(id) || modules.has(alias)) return '\0shepherd-start-card-bridge'
      },
      load(id) {
        if (id === '\0shepherd-start-card-bridge') return bridge
      },
    },
    react(),
    tailwindcss(),
  ],
  resolve: { alias: { '@': path.resolve('src') } },
  server: { host: '127.0.0.1', strictPort: true },
})
