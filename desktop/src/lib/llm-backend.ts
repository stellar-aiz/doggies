import { getProjectSetting } from './project-settings'
import { spawnDoggies, type SpawnDoggiesOptions } from './doggies'
import type { SecretCapability } from './secrets'

export async function resolveLlmBackend(repoRoot: string, projectDir: string, pinned?: SecretCapability | null): Promise<SecretCapability> {
  const backend = pinned ?? await getProjectSetting(repoRoot, projectDir, 'llm.backend') ?? 'claude'
  if (backend !== 'claude' && backend !== 'codex') throw new Error('未対応の backend 設定です。')
  return backend
}

export function spawnLlmDoggies(options: Omit<SpawnDoggiesOptions, 'secretCapabilities'> & {
  projectDir: string
  backend?: SecretCapability | null
}): ReturnType<typeof spawnDoggies> {
  const { projectDir, backend: pinned, ...spawnOptions } = options
  const start = (backend: SecretCapability) => {
    const args = [...spawnOptions.args.slice(0, 2), '--backend', backend, ...spawnOptions.args.slice(2)]
    return spawnDoggies({ ...spawnOptions, args, secretCapabilities: [backend] })
  }
  return pinned ? start(pinned) : resolveLlmBackend(options.repoRoot, projectDir).then(start)
}
