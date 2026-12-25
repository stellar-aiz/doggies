// 会議開始カード（#2586 / #3159）の専用検証エントリ。production config から参照しない。
// 実 ShepherdPane と実 provider を描画し、外部 I/O だけを置き換える（LLM・CLI は起動しない）。
//
// 起動: npm run dev -- --config uat/shepherd-start-card.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/shepherd-start-card.html?scenario=ready|no-project|preparing|setup-failed|meeting-recording|audio-selection|loading|settings-error|saving&lang=ja|en&theme=light|dark
import path from 'node:path'
import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// fixture: shepherd-post-meeting — provision 済みの desktop_home からダミー案件だけを渡す。
const home = process.env.VITE_DOGGIES_FIXTURE_HOME
const project = home && JSON.parse(readFileSync(path.join(home, '.doggies/config/projects.json'), 'utf8'))
  .projects.find(p => p.name === 'uat-dummy')
const bridge = `
export const fixtureProject = ${JSON.stringify(project || null)};
export function useDobermanChat(){return {jobs:{}}}
export function useCompletionNotifications(){return {enabled:false}}
export function sendCompletionNotification(){}
const ts=sessionStorage.getItem('meetingTs') || new Date().toLocaleString('sv-SE').replaceAll('-','').replaceAll(':','').replace(' ','-');
sessionStorage.setItem('meetingTs',ts);
const name=ts.slice(0,13).replace('-','_')+'_週次定例.md';
const relPath='1_Communication/Minutes/'+name;
const progress={done:13,total:20,audio_position_s:390,audio_total_s:600,eta_s:100};
const state=()=>sessionStorage.getItem('meeting');
const setState=value=>sessionStorage.setItem('meeting',value);
const minutes=()=>({minutes_path:fixtureProject.path+'/'+relPath,text:'# 週次定例'});

const params=new URLSearchParams(location.search);
const scenario=params.get('scenario')||'ready';
export const DEFAULT_SHEPHERD_LANGUAGE='ja';
const never=()=>new Promise(()=>{});
const devices=[
  {source:'onsite',id:'mic',name:'内蔵マイク',default:true,peak:null},
  {source:'onsite',id:'usb',name:'USB マイク',default:false,peak:null},
  {source:'remote',id:'speaker',name:'スピーカー',default:true,peak:0.4},
  {source:'remote',id:'phones',name:'ヘッドセット',default:false,peak:0.1},
];
let disconnected=false;
export async function spawnOneShot(_repo,args){
  if(args[1]!=='audio-check')throw new Error('音源確認専用');
  const inputs={};
  if(args.includes('--test')){
    for(const source of ['onsite','remote']){
      const flag=source==='onsite'?'--microphone-id':'--playback-id';
      const device=devices.find(d=>d.source===source&&(args.includes(flag)?d.id===args[args.indexOf(flag)+1]:d.default));
      inputs[source]={id:device.id,name:device.name,state:'active',peak:0.2};
    }
  }
  return {devices:devices.filter(d=>!disconnected||d.id!=='phones'),inputs,errors:{}};
}
export function runShepherdListen({onEvent,onClose,audioSelection}){
  if(scenario==='shepherd-post-meeting'){
    const send=(event,payload)=>onEvent({event,payload});
    setState('live');
    setTimeout(()=>{
      send('listen_started',{session_ts:ts,project_name:fixtureProject.name});
      send('audio_input_status',{source:'onsite',state:'active'});
    },50);
    return {stop(){
      setState('transcription');
      send('post_meeting_started',{session_ts:ts,steps:['minutes']});
      send('post_meeting_progress',{step:'transcription',...progress});
      const timer=setInterval(()=>{
        const step=state();
        if(step==='transcription')return;
        if(step==='minutes'){send('post_meeting_progress',{step});return}
        clearInterval(timer);
        if(step==='failed')send('post_meeting_failed',{error:'議事録生成サービスに接続できませんでした'});
        else {
          send('post_meeting_progress',{step:'transcription',...progress,done:20,failed:step==='partial'?1:0});
          send('minutes_written',minutes());
        }
        onClose({code:step==='failed'?1:0,signal:null});
      },300);
    }};
  }
  if(scenario==='audio-selection'){
    const send=(event,payload)=>onEvent({event,payload});
    const active=new Set();
    const tick=()=>active.forEach(source=>send('audio_input_status',{source,state:'active',peak:0.2}));
    const timer=setInterval(tick,900);
    function selectAudio(source,device_id){
      active.delete(source);
      send('audio_device_selected',{source,device_id});
      send('audio_input_status',{source,state:'waiting'});
      const device=devices.find(d=>d.source===source&&(device_id?d.id===device_id:d.default));
      send('audio_capture_target',{source,mode:'device',name:device.name});
      if(device_id==='phones'){
        disconnected=true;
        send('audio_capture_failed',{source,reason:'ヘッドセットが切断されました。機器を選び直すか、自動に戻してください。'});
      }else setTimeout(()=>{active.add(source);tick()},1000);
    }
    setTimeout(()=>{
      send('listen_started',{session_ts:'20260101-120000'});
      send('audio_capture_started',{source:'onsite'});
      for(const source of ['onsite','remote'])selectAudio(source,audioSelection[source]??null);
    },50);
    return {selectAudio,stop(){clearInterval(timer)},kill(){clearInterval(timer)}};
  }
  if(scenario==='meeting-recording'){
    const status=()=>onEvent({event:'audio_input_status',payload:{source:'meeting',state:'active',peak:0.5}});
    setTimeout(status,50);
    const timer=setInterval(status,1000);
    return {stop(){clearInterval(timer)},kill(){clearInterval(timer)}};
  }
  return {stop(){},kill(){}};
}
// Issue #526: 失敗した会議の録音を「未議事録の記録」からやり直す。成功として議事録を保存する。
export function runRegenerateMinutes({onEvent}){
  setTimeout(()=>{setState('saved');onEvent({event:'minutes_written',payload:minutes()})},300);
  return {cancel(){}};
}
export function runIngest(){return {cancel(){}}}
export async function listActiveRecordings(){
  const step=state();
  const active=['live','transcription','minutes'].includes(step);
  const post=step==='live'?undefined:{step,...progress};
  return {recordings:active?[{projectDir:fixtureProject.path,sessionTs:ts,stopRequested:!!post,post}]:[],uncheckedProjectDirs:[]};
}
export async function requestRecordingStop(){setState('transcription')}
// Issue #526: sessionStorage の recording=kept のときだけ録音を残す。失敗で終わるまでは処理中として返す。
export async function listRecordings(){
  const step=state();
  if(sessionStorage.getItem('recording')!=='kept'||!['transcription','minutes','failed'].includes(step))return [];
  return [{sessionTs:ts,transcriptBytes:12,preview:'（録音の冒頭）',audioFile:null,minutesRel:null,busy:step!=='failed'}];
}
export function runShepherdLead(){return {promise:never(),cancel(){}}}
export function listPostMeetingExtras(){return Promise.resolve([])}
export function runPostMeetingExtras(){return {cancel(){}}}
export async function appendAppLog(){}
export async function getAppLogDir(){return '/tmp/shepherd-start-card-uat'}
export function recordAppDiagnostic(){}
export function installRendererDiagnostics(){return ()=>{}}
export function useActiveProject(){
  if(scenario==='shepherd-post-meeting')return fixtureProject;
  if(scenario==='audio-selection')return {name:'sample',path:'/tmp/shepherd-start-card-uat/sample'};
  return scenario==='no-project'?null:{name:'dev_aiz_branding',path:'/tmp/shepherd-start-card-uat/dev_aiz_branding'};
}
export function useSelectedPaths(){return {paths:[],toggle(){},clear(){},openTree(){}}}
const phase=scenario==='preparing'?'downloading':scenario==='setup-failed'?'failed':'completed';
export function useSetupState(){return {states:{shepherd:{phase,assets:{}},husky:{phase:'completed',assets:{}}},consentGiven:true,giveConsent(){}}}
export function useRegisterViewedWork(){}
export async function listMinutes(){return []}
export async function findMinutesByName(){return []}
export class MinutesSearchIncompleteError extends Error {}
export async function listMinutesDir(){return {folders:[],minutes:['saved','partial'].includes(state())?[{name,relPath}]:[]}}
export async function readProjectFile(_,file){
  if(!['saved','partial'].includes(state()))return '';
  return file===relPath?minutes().text:JSON.stringify({minutes_rel:relPath});
}
export async function tryWorkPlaces(path,attempt){return {path,value:await attempt(path)}}
export async function writeProjectFile(){}
export async function readProjectFileForEdit(dir,file){
  return file===relPath?{status:'ready',text:await readProjectFile(dir,file)}:{status:'missing'};
}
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
  '@/lib/shepherd', '@/lib/app-log', '@/components/layout', '@/hooks/useSetupState',
  '@/hooks/useCompletionNotifications', '@/hooks/useDobermanChat',
  '@/lib/project-files', '@/lib/chat', '@/lib/user-settings', '@tauri-apps/api/core', '@tauri-apps/api/event',
])

export default defineConfig({
  // 音源選択の検証では TAURI_ENV_PLATFORM=windows を指定する。
  envPrefix: ['VITE_', 'TAURI_ENV_'],
  optimizeDeps: { entries: ['uat/shepherd-start-card.html'] },
  plugins: [
    {
      name: 'shepherd-start-card-fixture',
      enforce: 'pre',
      resolveId(id, importer) {
        if (id === './doggies-oneshot' && importer?.endsWith('/shepherd-audio.ts')) return '\0shepherd-start-card-bridge'
        const alias = id.replace(path.resolve('src') + '/', '@/').replace(/\.(tsx?|jsx?)$/, '')
        if (id === './project-files' && importer?.endsWith('/recording-result.ts')) return '\0shepherd-start-card-bridge'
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
