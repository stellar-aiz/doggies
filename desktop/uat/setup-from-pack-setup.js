// 「ファイルから入れる」（#55）の UAT 用に、lib/setup の起動だけを差し替える。状態の畳み込み（applySetupEvent 等）は本物。
// URL の pack=ok|missing|plugins で（plugins は #59: パックの plugins/ の plugin も入る）、Core（doggies deps ensure --pack）が返す JSONL を真似る。
export * from '../src/lib/setup.ts'

const outcome = new URLSearchParams(location.search).get('pack') || 'ok'
const ASSET = 'gguf:qwen3-asr-0.6b'
const PLUGIN = 'plugin:duediligence@0.3.0'

export async function runSetupFromPack(pack, options) {
  window.packUat = { pack }
  const send = (event, payload) => options.onEvent({ ts: new Date().toISOString(), level: 'info', stage: null, event, payload })
  send('stream_started', { doggies_version: 'uat', protocol_version: 1 })
  send('asset_queued', { asset: ASSET })
  send('asset_download_started', { asset: ASSET })
  setTimeout(() => {
    if (outcome === 'missing') {
      send('asset_download_failed', { asset: ASSET, error: `依存パックにモデルのファイルがありません: ${pack}/models/Qwen3-ASR-0.6B-Q5_K_M.gguf` })
      send('setup_completed', { succeeded: [], failed: [ASSET] })
      options.onClose?.({ code: 1, signal: null })
    } else {
      window.packUat.done = true
      send('asset_download_completed', { asset: ASSET })
      const plugins = outcome === 'plugins' ? [PLUGIN] : []
      for (const asset of plugins) {
        send('asset_queued', { asset })
        send('asset_download_started', { asset })
        send('asset_download_completed', { asset })
      }
      send('setup_completed', { succeeded: [ASSET, ...plugins], failed: [] })
      options.onClose?.({ code: 0, signal: null })
    }
  }, Number(new URLSearchParams(location.search).get('delay') || 800))
  return { cancel() {} }
}
export async function runShepherdSetup() { throw new Error('UAT ではダウンロードしない') }
