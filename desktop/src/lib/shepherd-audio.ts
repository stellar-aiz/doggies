import { spawnOneShot } from './doggies-oneshot'

export type AudioSource = 'onsite' | 'remote'
export type AudioSelection = Partial<Record<AudioSource, string | null>>
export type SelectAudio = (source: AudioSource, id: string | null) => void | Promise<void>

export function audioDeviceArgs(selection: AudioSelection = {}): string[] {
  const args = []
  if (selection.onsite) args.push('--microphone-id', selection.onsite)
  if (selection.remote) args.push('--playback-id', selection.remote)
  return args
}

export type AudioCheckMode = 'devices' | 'test' | 'tone'
export type AudioCheck = {
  devices: { source: AudioSource; id: string; name: string; default: boolean; peak: number | null }[]
  inputs: Partial<Record<AudioSource, {
    state: 'waiting' | 'silent' | 'active' | 'failed'
    peak: number | null
    id: string | null; name: string | null
  }>>
  errors: Partial<Record<AudioSource | "tone", string>>
}

// セッションや LLM を使わない。完了時に結果の JSON が 1 行届く。
export function runAudioCheck(repoRoot: string, mode: AudioCheckMode, selection?: AudioSelection): Promise<AudioCheck> {
  const args = ['shepherd', 'audio-check', '--json']
  if (mode !== 'devices') args.push('--test', ...audioDeviceArgs(selection))
  if (mode === 'tone') args.push('--tone')
  return spawnOneShot(repoRoot, args, '音源の確認結果がありません', (result) =>
    'devices' in result && Array.isArray(result.devices) && 'inputs' in result && 'errors' in result
      ? { value: result as AudioCheck } : undefined)
}

export function peakLabel(peak: number | null | undefined): string | null {
  if (peak == null || !Number.isFinite(peak)) return null
  if (peak > 0 && peak < 0.01) return '<1%'
  return Math.round(Math.max(0, Math.min(peak, 1)) * 100) + '%'
}
