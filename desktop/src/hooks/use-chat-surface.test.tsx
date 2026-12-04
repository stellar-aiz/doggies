// @vitest-environment jsdom
// #2878: 送信=上端、表示=末尾。読み戻し中の位置を内容追加で奪わない。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, render, screen } from "@testing-library/react"
import { useState } from "react"
import { useChatSurface, type ChatSurfaceAnchor } from "@/hooks/use-chat-surface"

let frames: { id: number; cb: FrameRequestCallback }[] = []
let sequence = 0
const flush = () => act(() => {
  const pending = frames
  frames = []
  for (const frame of pending) frame.cb(0)
})
const scrollIntoView = vi.fn(function (this: HTMLElement) {
  const scroll = this.closest('[data-testid="scroll"]') as HTMLElement
  scroll.scrollTop = 600
})
const observers = new Map<Element, ResizeObserverCallback>()
beforeEach(() => {
  frames = []
  sequence = 0
  observers.clear()
  Element.prototype.scrollIntoView = scrollIntoView
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(400)
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(1000)
  vi.stubGlobal('ResizeObserver', class {
    private callback: ResizeObserverCallback
    constructor(callback: ResizeObserverCallback) { this.callback = callback }
    observe(el: Element) { observers.set(el, this.callback) }
    disconnect() { for (const [el, cb] of observers) if (cb === this.callback) observers.delete(el) }
  })
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    const id = ++sequence
    frames.push({ id, cb })
    return id
  })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames = frames.filter(f => f.id !== id) })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.clearAllMocks() })

function Surface({ anchor = 'turn-start', mounted = true }: { anchor?: ChatSurfaceAnchor; mounted?: boolean }) {
  const [conversationKey, setKey] = useState('test')
  const [items, setItems] = useState(0)
  const { scrollRef, anchorRef, turnRef, turnMinHeight, beginTurn } = useChatSurface({ anchor, conversationKey })
  return <>
    <button onClick={() => { setItems(n => n + 1); beginTurn() }}>send</button>
    <button onClick={() => setKey(key => key === 'test' ? 'other' : 'test')}>switch</button>
    <button onClick={() => setItems(n => n + 1)}>history</button>
    {mounted && <div ref={scrollRef} data-testid="scroll">
      <div data-testid="content">{Array.from({ length: items }, (_, i) => <div key={i}>block {i}</div>)}</div>
      <div ref={turnRef} data-testid="turn" style={{ minHeight: turnMinHeight }}><div ref={anchorRef} data-testid="anchor" /></div>
    </div>}
  </>
}
const click = (label: string) => act(() => screen.getByText(label).click())
const scroll = () => screen.getByTestId('scroll')
const dimension = (el: HTMLElement, name: string, value: number) => Object.defineProperty(el, name, { value, configurable: true })
const resize = (el: HTMLElement = screen.getByTestId('content')) => {
  expect(observers.has(el)).toBe(true)
  act(() => observers.get(el)?.([], {} as ResizeObserver))
  flush()
}
const userScroll = (top: number) => act(() => {
  scroll().scrollTop = top
  scroll().dispatchEvent(new Event('scroll'))
})

describe.each(['turn-start', 'bottom'] as const)('%s の表示と追従', anchor => {
  it('初回表示は末尾。送信用の目印を使わない', () => {
    render(<Surface anchor={anchor} />)
    flush()
    expect(scroll().scrollTop).toBe(600)
    expect(scrollIntoView).not.toHaveBeenCalled()
  })
  it('条件付きの領域が後からマウントされても末尾', () => {
    const view = render(<Surface anchor={anchor} mounted={false} />)
    flush()
    view.rerender(<Surface anchor={anchor} />)
    flush()
    expect(scroll().scrollTop).toBe(600)
  })
  it('会話切替は読み戻しを解除し、非同期の履歴の伸びにも追従', async () => {
    render(<Surface anchor={anchor} />)
    flush()
    userScroll(200)
    click('switch')
    flush()
    expect(scroll().scrollTop).toBe(600)
    await act(async () => click('history'))
    dimension(scroll(), 'scrollHeight', 1500)
    resize()
    expect(scroll().scrollTop).toBe(1100)
    expect(screen.getByTestId('turn').style.minHeight).toBe('')
  })
  it('読み戻し中の増加は動かず、末尾へ戻ると再開', () => {
    render(<Surface anchor={anchor} />)
    flush()
    userScroll(200)
    dimension(scroll(), 'scrollHeight', 1200)
    resize()
    expect(scroll().scrollTop).toBe(200)
    userScroll(800)
    dimension(scroll(), 'scrollHeight', 1400)
    resize()
    expect(scroll().scrollTop).toBe(1000)
  })
  it('末尾付近でも上へ動かしたら追従を止める', () => {
    render(<Surface anchor={anchor} />)
    flush()
    userScroll(580)
    dimension(scroll(), 'scrollHeight', 1200)
    resize()
    expect(scroll().scrollTop).toBe(580)
  })
  it('非表示中の内容追加では動かず、再表示時に最新の末尾へ', () => {
    render(<Surface anchor={anchor} />)
    flush()
    userScroll(200)
    dimension(scroll(), 'clientHeight', 0)
    resize(scroll())
    userScroll(0) // display:none に伴うブラウザの scroll イベント
    dimension(scroll(), 'scrollHeight', 1600)
    resize()
    expect(scroll().scrollTop).toBe(0)
    dimension(scroll(), 'clientHeight', 400)
    resize(scroll())
    expect(scroll().scrollTop).toBe(1200)
    dimension(scroll(), 'scrollHeight', 1800)
    resize()
    expect(scroll().scrollTop).toBe(1400)
  })
  it('新しい直下要素と、その後の画像等の伸びも監視する', async () => {
    render(<Surface anchor={anchor} />)
    flush()
    const card = document.createElement('div')
    await act(async () => scroll().append(card))
    dimension(scroll(), 'scrollHeight', 1400)
    resize(card)
    expect(scroll().scrollTop).toBe(1000)
    await act(async () => card.remove())
    expect(observers.has(card)).toBe(false)
  })
})

describe('送信の上端配置', () => {
  it('送信で高さを確保し、短い返答も上端に保ち、長くなると追従', () => {
    render(<Surface />)
    flush()
    userScroll(200)
    click('send')
    flush()
    expect(screen.getByTestId('turn').style.minHeight).toBe('368px')
    expect(scrollIntoView).toHaveBeenCalledExactlyOnceWith({ behavior: 'auto', block: 'start' })
    resize()
    expect(scroll().scrollTop).toBe(600)
    dimension(scroll(), 'scrollHeight', 1500)
    resize()
    expect(scroll().scrollTop).toBe(1100)
  })
  it('短い返答では領域が伸縮しても送信後の上端を保つ', () => {
    render(<Surface />)
    click('send')
    flush()
    dimension(screen.getByTestId('turn'), 'scrollHeight', 368)
    dimension(scroll(), 'scrollHeight', 1100)
    resize()
    expect(scroll().scrollTop).toBe(600)
    dimension(scroll(), 'clientHeight', 450)
    resize(scroll())
    expect(scroll().scrollTop).toBe(600)
    dimension(screen.getByTestId('turn'), 'scrollHeight', 700)
    resize()
    expect(scroll().scrollTop).toBe(650)
  })
  it('上端に届かない不足分を実測で補正してから移動 (#2828)', () => {
    render(<Surface />)
    const target = screen.getByTestId('anchor')
    const turn = screen.getByTestId('turn')
    dimension(scroll(), 'scrollHeight', 700)
    vi.spyOn(window, 'getComputedStyle').mockReturnValue({ scrollMarginTop: '16px', scrollPaddingTop: '0px' } as CSSStyleDeclaration)
    vi.spyOn(scroll(), 'getBoundingClientRect').mockReturnValue({ top: 0 } as DOMRect)
    vi.spyOn(target, 'getBoundingClientRect').mockReturnValue({ top: 420 } as DOMRect)
    vi.spyOn(turn, 'getBoundingClientRect').mockReturnValue({ height: 380 } as DOMRect)
    click('send')
    flush()
    expect(turn.style.minHeight).toBe('485px')
    expect(scrollIntoView).not.toHaveBeenCalled()
    flush()
    expect(scrollIntoView).toHaveBeenCalledOnce()
  })
  it('連続送信は1フレームに畳み、会話切替で古い配置を取り消す', () => {
    render(<Surface />)
    click('send')
    click('send')
    flush()
    expect(scrollIntoView).toHaveBeenCalledOnce()
    click('send')
    click('switch')
    flush()
    expect(scrollIntoView).toHaveBeenCalledOnce()
    expect(screen.getByTestId('turn').style.minHeight).toBe('')
  })
  it('会話を離れて戻っても古い送信用の空白を復活させない', () => {
    render(<Surface />)
    click('send')
    flush()
    click('switch')
    flush()
    click('switch')
    flush()
    expect(screen.getByTestId('turn').style.minHeight).toBe('')
    expect(scroll().scrollTop).toBe(600)
  })
  it('再表示では送信用の空白を外す', () => {
    render(<Surface />)
    click('send')
    flush()
    dimension(scroll(), 'clientHeight', 0)
    resize(scroll())
    dimension(scroll(), 'clientHeight', 400)
    resize(scroll())
    expect(screen.getByTestId('turn').style.minHeight).toBe('')
    expect(scroll().scrollTop).toBe(600)
  })
  it('表示領域のリサイズでは送信に必要な高さも追従', () => {
    render(<Surface />)
    click('send')
    flush()
    dimension(scroll(), 'clientHeight', 600)
    resize(scroll())
    expect(screen.getByTestId('turn').style.minHeight).toBe('568px')
  })
  it('unmount は観測と未実行フレームを解除', () => {
    const view = render(<Surface />)
    click('send')
    view.unmount()
    flush()
    expect(observers.size).toBe(0)
    expect(scrollIntoView).not.toHaveBeenCalled()
  })
  it('bottom の更新宣言も読み戻しを奪わない', () => {
    render(<Surface anchor="bottom" />)
    flush()
    userScroll(200)
    click('send')
    flush()
    expect(scroll().scrollTop).toBe(200)
    userScroll(600)
    click('send')
    dimension(scroll(), 'scrollHeight', 1200)
    flush()
    expect(scroll().scrollTop).toBe(800)
    expect(scrollIntoView).not.toHaveBeenCalled()
  })
})
