// チャット入力欄への貼り付けで、文字と画像が同時に来たら文字を入れ、画像だけなら添付することを確かめる検証用ページ（Issue #176）。
// 入力欄の onPaste・添付の下書き・添付チップは Husky / Doberman / ランチャーと同じ実部品（pasteAttachments、
// useChatAttachmentDrafts、ChatAttachmentChips）。保存の IPC（import_chat_attachment）だけを mockIPC で受け、
// プロジェクトには書き込まない。クリップボードはブラウザの本物を使う（Playwright で text/plain と image/png を書いて Ctrl+V）。
//
// 起動: npm run dev -- --port <endpoints.desktop_dev の port>
// 画面: /uat/chat-paste.html?lang=ja|en
import React, { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { applyLanguage } from '../src/lib/i18n'
import { useChatAttachmentDrafts } from '../src/hooks/use-chat-attachment-drafts'
import { ChatAttachmentChips, pasteAttachments } from '../src/components/ai-agent/chat-attachment-controls'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
globalThis.isTauri = true
mockIPC(async (cmd, args) => cmd === 'import_chat_attachment'
  ? { relPath: `2_Data/ChatAttachments/${args.importId}/${args.name}`, name: args.name, bytes: atob(args.dataBase64).length }
  : null, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')

function Page() {
  const [text, setText] = useState('')
  const drafts = useChatAttachmentDrafts('/tmp/doggies-uat/chat-paste', true)
  const controls = drafts.controls('composer')
  return <div className="mx-auto mt-8 w-[560px] rounded-lg border border-border bg-background">
    <ChatAttachmentChips controls={controls} />
    <textarea data-testid="composer" className="block h-32 w-full resize-none bg-transparent p-3 text-sm outline-none"
      value={text} onChange={(event) => setText(event.target.value)}
      onPaste={(event) => pasteAttachments(event, controls.addFiles)} />
    <p data-testid="count" className="border-t border-border px-3 py-1 text-xs text-muted-foreground">attachments={controls.entries.length}</p>
  </div>
}

createRoot(document.getElementById('root')).render(<StrictMode><Page /></StrictMode>)
