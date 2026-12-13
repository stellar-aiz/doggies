// AiAgentPanel の Husky の画面と同じ組み方で、メンションの帯・一覧・確認画面を置く（#177 第 3 段）。
import React, { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { mockIPC } from '@tauri-apps/api/mocks'
import { ChevronLeft, Sparkles } from 'lucide-react'
import { applyLanguage, translate as uiT } from '../src/lib/i18n'
import { AgentTab } from '../src/components/ai-agent/agent-tab'
import { AgentHeading, SuggestionSection } from '../src/components/ai-agent/agent-heading'
import { SUGGESTIONS } from '../src/components/ai-agent/agents'
import { ChatComposer } from '../src/components/ai-agent/chat-composer'
import { ChatList, ChatRow } from '../src/components/ai-agent/chat-list'
import { MentionList, MentionReview, MentionWatchBar } from '../src/components/ai-agent/husky-mentions'
import { SkillLaunchButton } from '../src/components/ai-agent/skill-launch-button'
import { Button } from '../src/components/ui/button'
import { Tabs, TabsList } from '../src/components/ui/tabs'
import { PaneLayoutProvider, usePaneAvailability } from '../src/hooks/pane-layout-provider'
import '../src/globals.css'

const params = new URLSearchParams(location.search)
const scenario = params.get('scenario') ?? 'home'
globalThis.isTauri = true
mockIPC(async () => null, { shouldMockEvents: true })
applyLanguage(params.get('lang') === 'en' ? 'en' : 'ja')
if (params.get('theme') === 'dark') document.documentElement.classList.add('dark')

const at = (time) => `2026-12-13T${time}:00+09:00`
const row = (id, time, status, text, more) => ({
  id, connector: 'slack', sha256: id, at: at(time), text, thread_messages: 1, status,
  question: null, answer: null, sent_text: null, sources: [], reason: null, ...more,
})
const DRAFT = {
  question: '初稿の期限はいつか',
  answer: '初稿の期限は 12 月 14 日です。\n12 月 13 日の打ち合わせで、当初の 15 日から 1 日早まりました。',
  sources: ['1_Communication/Minutes/20261213_チャット.md', '1_Communication/Minutes/20261210_チャット.md'],
  thread_messages: 8,
}
const ASK = '@doggies 初稿の期限はいつ？'
const first = {
  draft: row('a', '16:43', 'draft', ASK, DRAFT),
  rejected: row('a', '16:43', 'draft', ASK, { ...DRAFT, answer: DRAFT.answer + '\n資料は https://example.com/draft にあります。' }),
  answering: row('a', '16:43', 'answering', ASK, { thread_messages: 8 }),
  sending: row('a', '16:43', 'sending', ASK, { ...DRAFT, sent_text: DRAFT.answer }),
  sent: row('a', '16:43', 'sent', ASK, { ...DRAFT, sent_text: DRAFT.answer }),
  unconfirmed: row('a', '16:43', 'unconfirmed', ASK, { ...DRAFT, sent_text: DRAFT.answer }),
  failed: row('a', '16:43', 'failed', ASK, { reason: 'url', thread_messages: 8 }),
}
const others = [
  row('b', '16:20', 'answering', '@doggies この件、誰が担当？'),
  row('c', '14:05', 'unconfirmed', '@doggies 会場はどこに決まった？', { sent_text: '会場は本社 3 階の会議室です。' }),
  row('d', '11:32', 'sent', '@doggies 先方のレビューは何日まで？', { sent_text: '先方のレビューは 12 月 17 日までです。' }),
]
const WATCH = {
  stopped: { state: 'stopped' },
  blocked: { state: 'blocked', message: '自分のチャットの ID が未設定なので、誰のメンションかを決められません。`doggies project settings set <project> connectors.slack.user_id <自分の ID>` で入れられます' },
  retrying: { state: 'retrying', message: 'slack につながりませんでした。ネットワークを確かめてください' },
}

function Page() {
  usePaneAvailability('session-list', true)
  const open = scenario in first
  const [mentions, setMentions] = useState(scenario === 'none' || scenario === 'blocked' ? [] : [first[scenario] ?? first.draft, ...others])
  const [selectedId, setSelectedId] = useState(open ? 'a' : null)
  const [watch, setWatch] = useState(WATCH[scenario] ?? { state: 'watching' })
  const [input, setInput] = useState('')
  const [edits, setEdits] = useState({})
  const selected = mentions.find((m) => m.id === selectedId)
  const todo = mentions.filter((m) => m.status === 'draft' || m.status === 'unconfirmed').length
  const act = (action, text) => setMentions((all) => all.map((m) => m.id !== selectedId ? m
    : { ...m, status: action === 'discard' ? 'discarded' : 'sent', sent_text: text || m.sent_text }))
  return (
    <div className="flex h-screen flex-col bg-background text-foreground">
      <div className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-2">
        <Tabs value="work" className="min-w-0 flex-1">
          <TabsList className="w-full">
            <AgentTab kind="meeting" />
            <AgentTab kind="work" notice={{ count: todo, label: uiT('確認待ちのメンション {{count}} 件', { count: todo }) }} />
            <AgentTab kind="plan" />
          </TabsList>
        </Tabs>
      </div>
      <div className="flex min-h-0 flex-1">
        <ChatList createLabel={uiT('新しい会話')} onCreate={() => setSelectedId(null)} toggleTitle={uiT('会話一覧を閉じる')}>
          <MentionList mentions={mentions} selectedId={selectedId} onSelect={setSelectedId} />
          <ChatRow title={uiT('新しいチャット')} selected={!selected} onSelect={() => setSelectedId(null)} />
          <ChatRow title="提案書の構成を見直したい" selected={false} onSelect={() => {}} />
        </ChatList>
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          {selected ? <>
            <div className="shrink-0 px-4 pt-3">
              <Button variant="ghost" size="sm" onClick={() => setSelectedId(null)} className="gap-1 px-2 text-xs text-muted-foreground">
                <ChevronLeft className="h-4 w-4" />{uiT('戻る')}
              </Button>
            </div>
            <MentionReview key={selected.id} mention={selected} text={edits[selected.id] ?? selected.answer ?? ''} onTextChange={(text) => setEdits((all) => ({ ...all, [selected.id]: text }))}
              onAction={act} onOpenSource={() => {}}
              error={scenario === 'rejected' ? 'URL かドメイン名のように見える書き方が入っています。投稿すると自動で開かれ、情報が外へ出ることがあります。消してから送ってください' : undefined} />
          </> : <>
            <div className="@container min-h-0 flex-1 overflow-y-auto px-4 pt-4 pb-4">
              <div className="mx-auto flex w-full max-w-3xl flex-col pt-4">
                <AgentHeading agent="work" className="px-4 pb-4" />
                <MentionWatchBar watch={watch} className="mb-4"
                  onStop={() => setWatch({ state: 'stopped' })} onResume={() => setWatch({ state: 'watching' })} onRetry={() => setWatch({ state: 'watching' })} />
                <SuggestionSection className="grid w-full grid-cols-1 gap-1 pb-4 @md:grid-cols-2">
                  {SUGGESTIONS.work.map((s) => (
                    <li key={s.prompt}><SkillLaunchButton icon={s.icon ?? Sparkles} title={uiT(s.title)} hint={s.hint ? uiT(s.hint) : undefined} /></li>
                  ))}
                </SuggestionSection>
              </div>
            </div>
            <div className="w-full shrink-0 px-4 py-3"><div className="mx-auto max-w-3xl">
              <ChatComposer value={input} onValueChange={setInput} onSubmit={() => {}} placeholder={uiT('メッセージを入力… (Enter で送信)')} busy={false} onStop={() => {}} sendDisabled />
            </div></div>
          </>}
        </div>
      </div>
    </div>
  )
}

createRoot(document.getElementById('root')).render(<PaneLayoutProvider><Page /></PaneLayoutProvider>)
