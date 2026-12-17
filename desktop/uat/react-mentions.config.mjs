// チャットのメンションの確認（#177 第 4 段）の専用検証エントリ。production config から参照しない。
// 実 ShepherdPane・実 ReactMentionsProvider・実部品（react-mentions.tsx）を描画し、外部 I/O だけを置き換える
// （CLI・LLM・チャットは起動しない）。メンションの行は react list --json の 1 行と同じ形。
//
// 起動: npm run dev -- --config uat/react-mentions.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/react-mentions.html?s=standby|live|review|instant|instant-ask|instant-review&lang=ja|en&theme=light|dark
//   instant は即時返答にした案件、instant-ask は切り替えの確認、instant-review は確認に回した下書きを開く（第 5 段）。
//   review は live の画面で「確認待ちのメンション」の 1 行を押すと開く（ページが自動で押す）。
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const bridge = `
const params=new URLSearchParams(location.search);
const scene=params.get('s')||'standby';const scenario=scene==='standby'?'ready':'meeting-recording';
export const DEFAULT_SHEPHERD_LANGUAGE='ja';
const never=()=>new Promise(()=>{});
export function runShepherdListen({onEvent}){
  if(scenario==='meeting-recording'){
    const status=()=>{for(const source of ['onsite','remote'])onEvent({event:'audio_input_status',payload:{source,state:'active',peak:0.5}})};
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
export function useActiveProject(){return PROJECT}
export function useSelectedPaths(){return {paths:[],toggle(){},clear(){},openTree(){}}}
const phase=scenario==='preparing'?'downloading':scenario==='setup-failed'?'failed':'completed';
export function useSetupState(){return {states:{shepherd:{phase,assets:{}},husky:{phase:'completed',assets:{}}},consentGiven:true,giveConsent(){}}}
export function useRegisterAgentRuns(){}
export async function listMinutes(){return []}
export async function findMinutesByName(){return []}
export class MinutesSearchIncompleteError extends Error {}
export async function listMinutesDir(_dir,rel){
  if(rel!=='1_Communication/Minutes')return {folders:[],minutes:[]};
  const m=(name)=>({name,relPath:rel+'/'+name});
  return {folders:[rel+'/202611'],minutes:[m('20261214_定例会議.md'),m('20261213_チャット.md'),m('20261212_チャット.md'),m('20261210_キックオフ.md')]};
}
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

// --- メンション（#177）。react watch・react list・react reply の代わり。本物の行の形（react list --json の 1 行）で返す。
export { mentionText, needsUser } from '/src/lib/react-mentions.ts';
export const canReceiveMentions=()=>true;
const PROJECT={name:'サンプル案件',path:'/tmp/react-mentions-uat/sample'};
export function useProjects(){return {projects:[PROJECT]}}
const at=(t)=>'2026-12-15T'+t+':00+09:00';
const base={connector:'slack',sha256:'x',request:'',dog:null,route:null,thread_messages:1,question:null,thread_notes:[],answer:null,sent_text:null,sources:[],reason:null,auto:null};
const ROWS=[
  {...base,id:'1',at:at('16:43'),text:'<@U1> 初稿の期限はいつ？',request:'初稿の期限はいつ？',status:'draft',dog:'shepherd',route:'default',thread_messages:4,
    question:'初稿の期限はいつですか？',thread_notes:['初稿は 15 日までという発言がある'],
    answer:'初稿の期限は 12/14 です。スレッドでは 15 日とありますが、12/13 の議事録で 1 日前倒しになっています。\\n\\n根拠：12/13 のチャットの議事録',
    sources:['1_Communication/Minutes/20261213_チャット.md']},
  {...base,id:'2',at:at('16:41'),text:'<@U1> この件、誰が担当だっけ？',request:'この件、誰が担当だっけ？',status:'answering',dog:'shepherd',route:'default'},
  {...base,id:'3',at:at('14:05'),text:'<@U1> /shepherd 会場はどこに決まった？',request:'会場はどこに決まった？',status:'unconfirmed',dog:'shepherd',route:'named',answer:'会場は本社 3 階です。',sent_text:'会場は本社 3 階です。'},
  {...base,id:'4',at:at('11:32'),text:'<@U1> 先方のレビューはいつまで？',request:'先方のレビューはいつまで？',status:'sent',dog:'shepherd',route:'default',answer:'12/17 までです。',sent_text:'12/17 までです。'},
];
export function runReactWatch({onEvent,onStarted,onMode,instant}){
  setTimeout(()=>{onStarted?.('claude');onMode?.(instant);onEvent({event:'react_status',payload:{state:'watching',detail_code:null,message:null}})},30);
  return {stop(){},setInstant(next){setTimeout(()=>onMode?.(next),0)}};
}
// 即時返答（第 5 段）の場面の行：自動で送った物・作っている物・確認に回した物（10 分超え・切り替え前）・要確認
const INSTANT_ROWS=[
  {...base,id:'7',at:at('16:52'),text:'<@U1> 次回の定例はいつ？',request:'次回の定例はいつ？',status:'answering',dog:'shepherd',route:'default'},
  {...base,id:'1',at:at('16:43'),text:'<@U1> 初稿の期限はいつ？',request:'初稿の期限はいつ？',status:'sent',auto:'sent',dog:'shepherd',route:'default',thread_messages:4,
    question:'初稿の期限はいつですか？',thread_notes:['初稿は 15 日までという発言がある'],
    answer:'初稿の期限は 12/14 です。12/13 の議事録で 1 日前倒しになっています。',sent_text:'初稿の期限は 12/14 です。12/13 の議事録で 1 日前倒しになっています。',
    sources:['1_Communication/Minutes/20261213_チャット.md']},
  {...base,id:'2',at:at('16:20'),text:'<@U1> 先方の窓口は誰になった？',request:'先方の窓口は誰になった？',status:'draft',auto:'too_late',dog:'shepherd',route:'default',thread_messages:2,
    question:'先方の窓口は誰になりましたか？',answer:'先方の窓口は、12/10 のキックオフから営業企画部の山田さんです。',sources:['1_Communication/Minutes/20261210_キックオフ.md']},
  {...base,id:'3',at:at('14:05'),text:'<@U1> /shepherd 会場はどこに決まった？',request:'会場はどこに決まった？',status:'unconfirmed',dog:'shepherd',route:'named',answer:'会場は本社 3 階です。',sent_text:'会場は本社 3 階です。'},
  {...base,id:'6',at:at('09:10'),text:'<@U1> 予算の上限はいくら？',request:'予算の上限はいくら？',status:'draft',auto:'before_switch',dog:'shepherd',route:'default',
    question:'予算の上限はいくらですか？',answer:'予算の上限は 1,200 万円です。',sources:['1_Communication/Minutes/20261212_チャット.md']},
];
export async function listMentions(){return {mentions:scene==='instant'||scene==='instant-review'?INSTANT_ROWS:ROWS,unreadable:new URLSearchParams(location.search).has('unreadable')}}
export async function replyMention(){return {status:'sent',reason:null,message:null}}
`

const modules = new Set([
  '@/lib/shepherd', '@/lib/connectors', '@/lib/app-log', '@/components/layout', '@/hooks/useSetupState', '@/hooks/useAgentRuns',
  '@/lib/project-files', '@/lib/chat', '@/lib/user-settings', '@tauri-apps/api/core', '@tauri-apps/api/event',
  '@/lib/react-mentions', '@/hooks/useProjects',
])

export default defineConfig({
  plugins: [
    {
      name: 'react-mentions-fixture',
      enforce: 'pre',
      resolveId(id) {
        const alias = id.replace(path.resolve('src') + '/', '@/').replace(/\.(tsx?|jsx?)$/, '')
        if (modules.has(id) || modules.has(alias)) return '\0react-mentions-bridge'
      },
      load(id) {
        if (id === '\0react-mentions-bridge') return bridge
      },
    },
    react(),
    tailwindcss(),
  ],
  resolve: { alias: { '@': path.resolve('src') } },
  server: { host: '127.0.0.1', strictPort: true },
})
