import { UiError } from "@/lib/ui-message"
// Husky deletion resolves only after one matching terminal and clean close.
import { spawnDoggies } from './doggies'
import { appendAppLog } from './app-log'

export function deleteHuskyChat(options: {
  repoRoot: string; projectDir: string; chatKey: string
}): Promise<void> {
  return new Promise((resolve, reject) => {
    let terminals = 0
    let failed = false
    const invocation = crypto.randomUUID()
    const fail = (kind: string) => {
      if (failed) return
      failed = true
      void appendAppLog(`husky delete-chat invocation=${invocation} phase=terminal reason=${kind}`).catch(() => {})
      reject(new UiError('会話を削除できませんでした。もう一度お試しください。'))
    }
    if (!options.chatKey.trim()) { fail('missing-key'); return }
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      args: ['husky', 'delete-chat', '--chat-key', options.chatKey, '--json', '--', options.projectDir],
      onEvent: (event) => {
        if (event.event === 'chat_deleted') {
          terminals++
          const payload = event.payload
          if (terminals !== 1 || !payload || typeof payload !== 'object' ||
              typeof payload.chat_key !== 'string' || !payload.chat_key.trim() ||
              payload.chat_key !== options.chatKey) fail('invalid-terminal')
        } else if (event.event === 'error') fail('error-terminal')
      },
      onUnparseableLine: () => fail('unparseable'),
      onError: () => fail('process-error'),
      onClose: ({ code, signal }) => {
        if (failed) return
        if (code !== 0 || signal != null || terminals !== 1) fail('invalid-close')
        else resolve()
      },
    }).catch(() => fail('spawn-error'))
  })
}
