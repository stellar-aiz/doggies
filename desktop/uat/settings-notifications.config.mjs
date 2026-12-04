// 作業終了の通知の設定カード（#2582）の専用検証エントリ。production config から参照しない。
// 実 SettingsPage と実 useCompletionNotifications を描画し、Tauri の IPC は entry 側の mockIPC で、
// doggies CLI を起動する user-settings だけをここで差し替える（OS 通知の許可は URL で指定）。
//
// 起動: npm run dev -- --config uat/settings-notifications.config.mjs --port <endpoints.desktop_dev の port>
// 画面: /uat/settings-notifications.html?permission=granted|default|denied|unsupported|unknown|fail
//        &ask=granted|denied|default（notification_enable の結果）&lang=ja|en
//        &engine=qwen|speech|none（文字起こしの手段のカードに出すもの。#3172。省くとカードを出さない）
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const userSettings = `
export async function getLlmBackend(){return 'claude'}
export async function setLlmBackend(){}
export async function getLiveTranscription(){return false}
export async function setLiveTranscription(){}
// 文字起こしの手段（#3172）。Core の in_use の代わりに、URL の engine で出すものを決める。
const params=new URLSearchParams(location.search);
const ENGINES={
  qwen:{recognizer:'transcribe-cpp:qwen3-asr-0.6b',modelName:'Qwen3-ASR 0.6B Q5_K_M'},
  speech:{recognizer:'doggies-speech',modelName:null},
  none:{recognizer:null,modelName:null},
};
export async function getTranscriptionInUse(){
  const engine=ENGINES[params.get('engine')];
  if(!engine)throw new Error('engine not given');
  return ['ja','en'].map((language)=>({language,...engine}));
}
`

const bridges = {
  '@/lib/user-settings': ['\0settings-notifications-user-settings', userSettings],
}

export default defineConfig({
  plugins: [
    {
      name: 'settings-notifications-fixture',
      enforce: 'pre',
      resolveId(id) {
        const alias = id.replace(path.resolve('src') + '/', '@/').replace(/\.(tsx?|jsx?)$/, '')
        return (bridges[id] ?? bridges[alias])?.[0]
      },
      load(id) {
        return Object.values(bridges).find(([virtual]) => virtual === id)?.[1]
      },
    },
    react(),
    tailwindcss(),
  ],
  resolve: { alias: { '@': path.resolve('src') } },
  server: { host: '127.0.0.1', strictPort: true },
})
