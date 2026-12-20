import { UiError } from "@/lib/ui-message"
// 会話の分岐（Issue #383）。各犬の `fork-chat` を 1 回呼び、作った会話の鍵を返す。分岐は会話を開かず、
// LLM も呼ばない（作った会話は既存の経路で開き、最初の依頼は利用者が送る）。続けてよいかの判定は Python が持つ。
import { spawnDoggies } from './doggies'
import { appendAppLog } from './app-log'

export type ChatBackend = 'claude' | 'codex'

export function forkChat(options: {
  repoRoot: string; projectDir: string; dog: 'husky' | 'doberman'; source: string; backend: ChatBackend
}): Promise<string> {
  return new Promise((resolve, reject) => {
    let created: string | null = null
    let terminals = 0
    let failed = false
    const invocation = crypto.randomUUID()
    const fail = (kind: string) => {
      if (failed) return
      failed = true
      void appendAppLog(`${options.dog} fork-chat invocation=${invocation} phase=terminal reason=${kind}`).catch(() => {})
      reject(new UiError('新しい会話を作れませんでした。元の会話は変わっていません。もう一度お試しください。'))
    }
    if (!options.source.trim()) { fail('missing-source'); return }
    spawnDoggies({
      secretCapabilities: [],
      repoRoot: options.repoRoot,
      args: [options.dog, 'fork-chat', '--from', options.source, '--backend', options.backend, '--json', '--', options.projectDir],
      onEvent: (event) => {
        if (event.event === 'chat_forked') {
          terminals++
          const payload = event.payload as Record<string, unknown> | null
          if (terminals !== 1 || !payload || typeof payload.chat_key !== 'string' || !payload.chat_key.trim() ||
              payload.source_key !== options.source || payload.backend !== options.backend) fail('invalid-terminal')
          else created = payload.chat_key
        } else if (event.event === 'error') fail('error-terminal')
      },
      onUnparseableLine: () => fail('unparseable'),
      onError: () => fail('process-error'),
      onClose: ({ code, signal }) => {
        if (failed) return
        if (code !== 0 || signal != null || terminals !== 1 || !created) fail('invalid-close')
        else {
          void appendAppLog(`${options.dog} fork-chat invocation=${invocation} phase=terminal result=forked`).catch(() => {})
          resolve(created)
        }
      },
    }).catch(() => fail('spawn-error'))
  })
}
