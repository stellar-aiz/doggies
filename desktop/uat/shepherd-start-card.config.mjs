// 会議開始カード（#2586 / #3159）の専用検証エントリ。production config から参照しない。
// 実 ShepherdPane と実 provider を描画し、外部 I/O だけを置き換える（LLM・CLI は起動しない）。
//
// 起動: npm run dev -- --config uat/shepherd-start-card.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/shepherd-start-card.html?scenario=ready|no-project|preparing|setup-failed|meeting-recording|loading|settings-error|saving|chat-idle|chat-fetching|chat-making|chat-done|chat-empty|chat-failed|chat-fetch-failed&lang=ja|en&theme=light|dark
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
// チャットから議事録を作成（#164）。scenario=chat-* のときだけ項目を出し、押すと決まった行を流す。
const chatScenario=scenario.startsWith('chat-')&&scenario!=='chat-context'?scenario:null;
export const canFetchConversations=(list)=>list.length>0;
export async function listConnectors(){return chatScenario?[{name:'slack'}]:[]}
export function runChatMinutes({onEvent,onClose}){
  const e=(event,payload)=>onEvent({event,payload});
  const day=(date,outcome,more)=>e('chat_minutes_day',{date,outcome,reason:null,path:outcome==='created'||outcome==='rebuilt'?'1_Communication/Minutes/'+date.replaceAll('-','')+'_チャット.md':null,...more});
  const fetched=(threads,messages)=>e('chat_minutes_fetched',{connector:'slack',ok:true,threads,messages,restarted:null});
  const started=(...pending)=>e('chat_minutes_started',{pending,skipped_runs:0});
  const end=(status,reason=null)=>{e('chat_minutes_finished',{status,reason});onClose({code:status==='failed'?1:0,signal:null})};
  setTimeout(()=>{
    if(chatScenario==='chat-fetching')return;
    if(chatScenario==='chat-empty'){fetched(0,0);started();return end('nothing_new')}
    if(chatScenario==='chat-fetch-failed'){
      e('chat_minutes_fetched',{connector:'slack',ok:false,detail_code:'auth_failed',message:'認証に失敗しました。token を確かめてください'});started();return end('nothing_new');
    }
    fetched(4,11);started('2026-12-10','2026-12-11','2026-12-12');day('2026-12-10','created');
    if(chatScenario==='chat-making')return;
    if(chatScenario==='chat-failed'){day('2026-12-11','failed',{reason:'empty',message:'議事録を作れませんでした'});day('2026-12-12','skipped');return end('failed','days_failed')}
    day('2026-12-11','rebuilt');day('2026-12-12','skipped');end('completed');
  },50);
  return {cancel(){}};
}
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
  '@/lib/shepherd', '@/lib/connectors', '@/lib/app-log', '@/components/layout', '@/hooks/useSetupState', '@/hooks/useAgentRuns',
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
