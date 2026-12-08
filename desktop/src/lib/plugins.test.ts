import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  announcePluginsChanged, getPluginActions, getPluginSuggestions, onPluginsChanged, parsePluginActions, parsePluginSuggestions, __testing,
} from './plugins'
import * as doggies from './doggies'
import type { DoggiesEnvelope } from './doggies'

const tauri = vi.hoisted(() => ({ emit: vi.fn(), listen: vi.fn(), appLog: vi.fn() }))
vi.mock('@tauri-apps/api/event', () => ({ emit: tauri.emit, listen: tauri.listen }))
vi.mock('./app-log', () => ({ appendAppLog: tauri.appLog }))

const listed = (plugins: unknown[]): DoggiesEnvelope => ({
  event: 'plugins_listed',
  ts: '2026-01-01T00:00:00.000',
  level: 'info',
  stage: null,
  payload: { root: '/r', root_exists: true, plugins },
})

describe('parsePluginSuggestions', () => {
  // core は family（#3274）ごとにカードをまとめて渡す。family の形そのものは個別の test で見る。
  const withSuggestions = (name: string, cards: unknown, status = 'installed') => ({
    name,
    status,
    dogs: [],
    suggestions: { husky: Array.isArray(cards) ? [{ name: 'f', title: 'F', cards }] : cards },
  })
  const one = (plugin: string, cards: unknown[]) => ({ plugin, families: [{ name: 'f', title: 'F', cards }] })

  it('installed の plugin の suggestions.husky を、plugin 一覧順・宣言順で取り出す', () => {
    expect(
      parsePluginSuggestions([
        withSuggestions('dd', [
          { title: 'DD を始める', hint: '案件の初動', prompt: '/dd:start' },
          { title: '論点整理', hint: '', prompt: '/dd:issues' },
        ]),
        withSuggestions('acme', [{ title: 'Acme', hint: 'h', prompt: '/acme:go' }]),
      ])
    ).toEqual([
      one('dd', [
        { title: 'DD を始める', hint: '案件の初動', prompt: '/dd:start' },
        { title: '論点整理', hint: '', prompt: '/dd:issues' },
      ]),
      one('acme', [{ title: 'Acme', hint: 'h', prompt: '/acme:go' }]),
    ])
  })

  it('launcher 文言を渡し、未指定や崩れた文言は汎用表示に委ねる', () => {
    expect(parsePluginSuggestions([withSuggestions('dd', [
      { title: 'A', hint: '', prompt: '/dd:a', launcher: { question: '何を調べる？', placeholder: '例: 会社名' } },
      { title: 'B', hint: '', prompt: '/dd:b', launcher: { question: '   ', placeholder: '例: 資料' } },
    ])])).toEqual([one('dd', [
      { title: 'A', hint: '', prompt: '/dd:a', launcher: { question: '何を調べる？', placeholder: '例: 会社名' } },
      { title: 'B', hint: '', prompt: '/dd:b', launcher: { placeholder: '例: 資料' } },
    ])])
  })

  it('files 型の宣言を配送し、不正な対象は Desktop でも捨てる', () => {
    const files = { folder: '3_Work', filename: 'INSTRUCTION.md', scope: 'children', selectionRequired: true }
    expect(parsePluginSuggestions([withSuggestions('dd', [
      { title: 'Files', hint: '', prompt: '/dd:a', launcher: { type: 'files', files } },
      { title: 'Escape', hint: '', prompt: '/dd:b', launcher: { type: 'files', files: { ...files, folder: '../outside' } } },
      { title: 'Basic', hint: '', prompt: '/dd:c', launcher: { type: 'basic' } },
    ])])).toEqual([one('dd', [
      { title: 'Files', hint: '', prompt: '/dd:a', launcher: { type: 'files', files } },
      { title: 'Basic', hint: '', prompt: '/dd:c', launcher: { type: 'basic' } },
    ])])
  })

  it('invalid な plugin・suggestions が無い/崩れた plugin・崩れたカードは捨てる', () => {
    expect(
      parsePluginSuggestions([
        withSuggestions('bad', [{ title: 'x', hint: '', prompt: '/bad:x' }], 'invalid'),
        { name: 'none', status: 'installed', dogs: [], suggestions: {} },
        { name: 'noobj', status: 'installed', suggestions: 'x' },
        withSuggestions('notarray', { title: 't' }),
        { status: 'installed', suggestions: { husky: [{ name: 'f', cards: [{ title: 'a', hint: '', prompt: '/a:a' }] }] } },
        withSuggestions('mix', [
          'str',
          null,
          { title: '', hint: '', prompt: '/mix:a' },
          { title: 't', hint: '', prompt: 3 },
          { title: 'no hint', prompt: '/mix:b' },
          { title: 'ok', hint: 'h', prompt: '/mix:c' },
        ]),
      ])
    ).toEqual([one('mix', [
      { title: 'no hint', hint: '', prompt: '/mix:b' },
      { title: 'ok', hint: 'h', prompt: '/mix:c' },
    ])])
    expect(parsePluginSuggestions(undefined)).toEqual([])
  })

  it('名前の無い family とカードが残らない family は捨て、family の題が無ければ名前を見出しにする（#3274）', () => {
    const card = { title: 't', hint: '', prompt: '/dd:a' }
    expect(parsePluginSuggestions([{
      name: 'dd',
      status: 'installed',
      suggestions: { husky: [
        { name: '', title: 'no name', cards: [card] },
        { name: 'empty', cards: [{ title: '', prompt: '/dd:x' }] },
        { name: 'nocards' },
        'str',
        { name: 'ops', cards: [card] },
        { name: 'ddx', title: '企業調査', cards: [card] },
      ] },
    }, withSuggestions('gone', [{ title: '', prompt: '/gone:a' }])])).toEqual([{ plugin: 'dd', families: [
      { name: 'ops', title: 'ops', cards: [card] },
      { name: 'ddx', title: '企業調査', cards: [card] },
    ] }])
  })

  it('getPluginSuggestions は 1 回の plugin list をメモ化する', async () => {
    __testing.resetPluginSuggestionsCache()
    vi.restoreAllMocks()
    vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
      options.onEvent(listed([withSuggestions('dd', [{ title: 't', hint: 'h', prompt: '/dd:t' }])]))
      return {} as never
    })
    expect(await getPluginSuggestions('/repo')).toHaveLength(1)
    await getPluginSuggestions('/repo')
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(1)
  })
})

describe('getPluginSuggestions', () => {
  beforeEach(() => {
    __testing.resetPluginSuggestionsCache()
    vi.restoreAllMocks()
  })

  it('結果を出さずに閉じたら reject し、キャッシュを残さない', async () => {
    vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
      options.onClose?.({ code: 2, signal: null })
      return {} as never
    })
    await expect(getPluginSuggestions('/repo')).rejects.toThrow('closed without emitting')
    await expect(getPluginSuggestions('/repo')).rejects.toThrow('closed without emitting')
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(2)
  })
})

describe('parsePluginActions（#2716 AC-3）', () => {
  const action = {
    title: '開発 repo',
    hint: 'repo を取り込む',
    run: 'repo-add',
    input: { name: 'repo', label: 'GitHub の repo', placeholder: 'github.com/org/repo' },
    grant: { tools: ['issue-list', 'pr-create'], prefix: 'repo' },
  }
  const withActions = (name: string, items: unknown, status = 'installed') => ({
    name,
    status,
    actions: { project_settings: items },
  })

  it('installed の plugin の actions.project_settings を宣言どおりに取り出す', () => {
    expect(parsePluginActions([withActions('fx', [action])])).toEqual([
      {
        plugin: 'fx',
        title: '開発 repo',
        hint: 'repo を取り込む',
        run: 'repo-add',
        input: { label: 'GitHub の repo', placeholder: 'github.com/org/repo' },
        grant: ['issue-list', 'pr-create'],
      },
    ])
  })

  it('installed でない plugin、宣言の無い plugin、崩れた項目は捨てる', () => {
    expect(parsePluginActions([withActions('fx', [action], 'invalid')])).toEqual([])
    expect(parsePluginActions([{ name: 'fx', status: 'installed' }])).toEqual([])
    expect(parsePluginActions([withActions('fx', [{ ...action, title: '' }])])).toEqual([])
    expect(parsePluginActions([withActions('fx', [{ ...action, run: 3 }])])).toEqual([])
    expect(parsePluginActions([withActions('fx', [{ ...action, input: { name: 'repo' } }])])).toEqual([])
    expect(parsePluginActions(null)).toEqual([])
  })

  it('hint / placeholder は欠けても空文字、grant は prefix が input.name と違えば null', () => {
    const [bare] = parsePluginActions([
      withActions('fx', [{ title: 't', run: 'r', input: { name: 'x', label: 'X' }, grant: { tools: ['a'], prefix: 'other' } }]),
    ])
    expect(bare.hint).toBe('')
    expect(bare.input.placeholder).toBe('')
    expect(bare.grant).toBeNull()
    const [empty] = parsePluginActions([withActions('fx', [{ ...action, grant: { tools: [], prefix: 'repo' } }])])
    expect(empty.grant).toBeNull()
  })
})

describe('getPluginActions', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    __testing.resetPluginSuggestionsCache()
  })

  it('suggestions と同じ 1 回の plugin list を共用する', async () => {
    const spy = vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (o) => {
      queueMicrotask(() =>
        o.onEvent?.(
          listed([
            {
              name: 'fx',
              status: 'installed',
              suggestions: { husky: [{ name: 'main', cards: [{ title: 'T', hint: '', prompt: '/fx:go' }] }] },
              actions: { project_settings: [{ title: 'A', run: 'r', input: { name: 'x', label: 'X' } }] },
            },
          ]),
        ),
      )
      return { kill: async () => {}, terminate: async () => {} } as unknown as doggies.DoggiesHandle
    })
    const [suggestions, actions] = await Promise.all([getPluginSuggestions('/r'), getPluginActions('/r')])
    expect(suggestions).toHaveLength(1)
    expect(actions).toEqual([{ plugin: 'fx', title: 'A', hint: '', run: 'r', input: { label: 'X', placeholder: '' }, grant: null }])
    expect(spy).toHaveBeenCalledTimes(1)
  })
})


describe('plugin の入れ替えの合図（#74）', () => {
  const plugin = (name: string) => ({ name, status: 'installed', dogs: [], suggestions: { husky: [{ name: 'f', title: 'F', cards: [{ title: 't', hint: '', prompt: `/${name}:t` }] }] } })
  let lists: unknown[][]

  beforeEach(() => {
    __testing.resetPluginSuggestionsCache()
    vi.restoreAllMocks()
    tauri.emit.mockReset().mockResolvedValue(undefined)
    tauri.listen.mockReset()
    tauri.appLog.mockReset().mockResolvedValue(undefined)
    lists = [[plugin('dd')], [plugin('dd'), plugin('acme')]]
    vi.spyOn(doggies, 'spawnDoggies').mockImplementation(async (options) => {
      options.onEvent(listed(lists.shift() ?? []))
      return {} as never
    })
  })

  const names = async () => (await getPluginSuggestions('/repo')).map((g) => g.plugin)

  it('AC-1: announcePluginsChanged は一覧を捨てて全ウィンドウに送り、次の読み出しは plugin list を呼び直す', async () => {
    expect(await names()).toEqual(['dd'])
    await announcePluginsChanged()
    expect(tauri.emit).toHaveBeenCalledWith('plugins-changed')
    expect(await names()).toEqual(['dd', 'acme'])
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(2)
    expect(tauri.appLog).toHaveBeenCalledWith('[plugins] announced plugins changed')
  })

  it('AC-1: 合図を受けたら一覧を捨ててから呼び返す。actions も新しい一覧を読む', async () => {
    let fire: () => void = () => {}
    const unlisten = vi.fn()
    tauri.listen.mockImplementation(async (name: string, handler: () => void) => {
      expect(name).toBe('plugins-changed')
      fire = handler
      return unlisten
    })
    expect(await names()).toEqual(['dd'])
    const seen: string[][] = []
    const stop = await onPluginsChanged(() => { void names().then((n) => seen.push(n)) })
    fire()
    await vi.waitFor(() => expect(seen).toEqual([['dd', 'acme']]))
    expect((await getPluginActions('/repo'))).toEqual([])
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(2)
    stop()
    expect(unlisten).toHaveBeenCalled()
  })

  it('合図の前に走り出した読み出しの結果は、捨てた後のキャッシュに戻らない', async () => {
    const pending: ((plugins: unknown[]) => void)[] = []
    vi.mocked(doggies.spawnDoggies).mockImplementation(async (options) => {
      pending.push((plugins) => options.onEvent(listed(plugins)))
      return {} as never
    })
    const stale = getPluginSuggestions('/repo')
    await announcePluginsChanged()
    const fresh = getPluginSuggestions('/repo')
    await vi.waitFor(() => expect(pending).toHaveLength(2))
    pending[0]([plugin('dd')])
    pending[1]([plugin('dd'), plugin('acme')])
    expect((await stale).map((g) => g.plugin)).toEqual(['dd'])
    expect((await fresh).map((g) => g.plugin)).toEqual(['dd', 'acme'])
    expect((await getPluginSuggestions('/repo')).map((g) => g.plugin)).toEqual(['dd', 'acme'])
    expect(doggies.spawnDoggies).toHaveBeenCalledTimes(2)
  })

  it('送れなくても投げず、失敗を applog に残す。このウィンドウの一覧は捨ててある', async () => {
    expect(await names()).toEqual(['dd'])
    tauri.emit.mockRejectedValue(new Error('no ipc'))
    await expect(announcePluginsChanged()).resolves.toBeUndefined()
    expect(tauri.appLog).toHaveBeenCalledWith('[plugins] announce plugins changed failed detail=no ipc')
    expect(await names()).toEqual(['dd', 'acme'])
  })
})
