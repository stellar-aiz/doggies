// 「ファイルから入れる」（#55・#59）の専用検証エントリ。production config から参照しない。
// 実 SetupProvider・SetupConsentDialog・SetupProgressIndicator・SettingsPage を描画し、フォルダ選択と
// Core の起動（lib/setup の runSetupFromPack）、文字起こしの手段の読み取りだけを差し替える。
//
// 起動: npm run dev -- --config uat/setup-from-pack.config.mjs --port <port>
// 画面: /uat/setup-from-pack.html?view=dialog|settings&pick=1|0&pack=ok|missing|plugins&lang=ja|en
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const dialog = `
const params=new URLSearchParams(location.search);
export async function chooseDirectory(){return params.get('pick')==='0'?null:'C:\\\\Users\\\\uat\\\\Desktop\\\\doggies-deps-pack-win-x64'}
export async function chooseSavePath(){return null}
`
const userSettings = `
export async function getLlmBackend(){return 'claude'}
export async function setLlmBackend(){}
export async function getLiveTranscription(){return false}
export async function setLiveTranscription(){}
export async function getTranscriptionInUse(){
  const ready=window.packUat&&window.packUat.done;
  const engine=ready?{recognizer:'transcribe-cpp:qwen3-asr-0.6b',modelName:'Qwen3-ASR 0.6B Q5_K_M'}:{recognizer:null,modelName:null};
  return ['ja','en'].map((language)=>({language,...engine}));
}
`

const bridges = {
  '@/lib/dialog': ['\0setup-from-pack-dialog', dialog],
  '@/lib/user-settings': ['\0setup-from-pack-user-settings', userSettings],
  '@/lib/setup': [path.resolve('uat/setup-from-pack-setup.js'), null],
}

export default defineConfig({
  plugins: [
    {
      name: 'setup-from-pack-fixture',
      enforce: 'pre',
      resolveId(id) {
        const alias = id.replace(path.resolve('src') + '/', '@/').replace(/\.(tsx?|jsx?)$/, '')
        return (bridges[id] ?? bridges[alias])?.[0]
      },
      load(id) {
        const found = Object.values(bridges).find(([virtual, body]) => virtual === id && body !== null)
        return found?.[1]
      },
    },
    react(),
    tailwindcss(),
  ],
  resolve: { alias: { '@': path.resolve('src') } },
  server: { host: '127.0.0.1', strictPort: true },
})
